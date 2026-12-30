# -*- coding: utf-8 -*-
"""Pure-Python ERC, Topological/SCC 4-Value Digital Simulator & Breadboard Wiring Exporter.

100% Python 3.12 standard library, zero external dependencies.
Supports all 25 ICs + 6 peripherals defined in chips.py.
"""

from __future__ import annotations

import copy
import itertools
import json
import re
from collections import defaultdict, deque
from typing import Any

import math
import user_store
from chips import (
    CHIPS as BUILTIN_CHIPS,
    get_chip,
    list_chips,
    normalize_netlist,
    normalize_power_name,
    resolve_pin,
    resolve_pin_error_hint,
    split_comp_id,
)

BUILTIN_SIM_CHIPS = frozenset(BUILTIN_CHIPS.keys())

# ---------------------------------------------------------------------------
# Constants & Truth Tables
# ---------------------------------------------------------------------------
SEQ_CHIPS = frozenset({"74HC74", "74HC161", "74HC191", "74HC194", "74HC374", "74HC573"})
EDGE_SEQ_CHIPS = frozenset({"74HC74", "74HC161", "74HC191", "74HC194", "74HC374"})
OPEN_DRAIN_CHIPS = frozenset({"74HC01", "74HC03", "74HC12"})
TRISTATE_CHIPS = frozenset({"74HC125", "74HC126", "74HC244", "74HC245", "74HC374", "74HC573"})
MAX_RIPPLE_EVENTS = 128

# Standard TI SN74LS48 / 74HC48 BCD-to-7-segment active-HIGH table (a, b, c, d, e, f, g)
_SEG48_TABLE: dict[int, tuple[int, ...]] = {
    0: (1, 1, 1, 1, 1, 1, 0),
    1: (0, 1, 1, 0, 0, 0, 0),
    2: (1, 1, 0, 1, 1, 0, 1),
    3: (1, 1, 1, 1, 0, 0, 1),
    4: (0, 1, 1, 0, 0, 1, 1),
    5: (1, 0, 1, 1, 0, 1, 1),
    6: (0, 0, 1, 1, 1, 1, 1),  # Classic 74LS48/HC48 omits segment a for digit 6
    7: (1, 1, 1, 0, 0, 0, 0),
    8: (1, 1, 1, 1, 1, 1, 1),
    9: (1, 1, 1, 0, 0, 1, 1),  # Classic 74LS48/HC48 omits segment d for digit 9
    10: (0, 0, 0, 1, 1, 0, 1),
    11: (0, 0, 1, 1, 0, 0, 1),
    12: (0, 1, 0, 0, 0, 1, 1),
    13: (1, 0, 0, 1, 0, 1, 1),
    14: (0, 0, 0, 1, 1, 1, 1),
    15: (0, 0, 0, 0, 0, 0, 0),
}
_SEG_NAMES = ("a", "b", "c", "d", "e", "f", "g")

# Reverse map from active-lit 7-segment pattern (a..g) -> decimal digit or special symbol.
# Includes both classic 74LS48/74HC48 (6 without a, 9 without d) and full-tail 6/9 variants.
_SEG7_PATTERN_TO_DIGIT: dict[tuple[int, ...], str] = {
    (1, 1, 1, 1, 1, 1, 0): "0",
    (0, 1, 1, 0, 0, 0, 0): "1",
    (1, 1, 0, 1, 1, 0, 1): "2",
    (1, 1, 1, 1, 0, 0, 1): "3",
    (0, 1, 1, 0, 0, 1, 1): "4",
    (1, 0, 1, 1, 0, 1, 1): "5",
    (0, 0, 1, 1, 1, 1, 1): "6",  # 74HC48/74LS48 digit 6
    (1, 0, 1, 1, 1, 1, 1): "6",  # Full-tail digit 6
    (1, 1, 1, 0, 0, 0, 0): "7",
    (1, 1, 1, 1, 1, 1, 1): "8",
    (1, 1, 1, 0, 0, 1, 1): "9",  # 74HC48/74LS48 digit 9
    (1, 1, 1, 1, 0, 1, 1): "9",  # Full-tail digit 9
}
_SEG48_NON_DEC_PATTERNS: dict[tuple[int, ...], int] = {
    _SEG48_TABLE[k]: k for k in (10, 11, 12, 13, 14)
}


# ---------------------------------------------------------------------------
# 4-value logic helpers (0, 1, 'Z', 'X')
# ---------------------------------------------------------------------------
def _to_logic(v: Any) -> int | str:
    if v in (0, False, "0"):
        return 0
    if v in (1, True, "1"):
        return 1
    if isinstance(v, str) and v.strip().upper() == "Z":
        return "Z"
    return "X"


def _l_not(a: int | str) -> int | str:
    if a == 0:
        return 1
    if a == 1:
        return 0
    return "X"


def _l_and(*args: int | str) -> int | str:
    if any(a == 0 for a in args):
        return 0
    if all(a == 1 for a in args):
        return 1
    return "X"


def _l_or(*args: int | str) -> int | str:
    if any(a == 1 for a in args):
        return 1
    if all(a == 0 for a in args):
        return 0
    return "X"


def _l_xor(a: int | str, b: int | str) -> int | str:
    if a in (0, 1) and b in (0, 1):
        return int(a) ^ int(b)
    return "X"


def _resolve_drivers(strong: list[int | str], weak: list[int | str]) -> int | str:
    s_active = [v for v in strong if v != "Z"]
    if s_active:
        if "X" in s_active:
            return "X"
        return s_active[0] if len(set(s_active)) == 1 else "X"
    w_active = [v for v in weak if v != "Z"]
    if w_active:
        if "X" in w_active:
            return "X"
        return w_active[0] if len(set(w_active)) == 1 else "X"
    return "Z"


def _bits_to_str(bits: list[int | str]) -> str:
    """Format LSB-first bit list into MSB-first binary/X string."""
    return "".join(str(b) for b in reversed(bits))


def _bits_to_int(bits: list[int | str]) -> int | None:
    if all(b in (0, 1) for b in bits):
        return sum(int(b) << i for i, b in enumerate(bits))
    return None


def _int_to_bits(val: int, width: int) -> list[int | str]:
    return [(val >> i) & 1 for i in range(width)]


# ---------------------------------------------------------------------------
# Tarjan SCC (returns SCCs in topological order: sources -> sinks)
# ---------------------------------------------------------------------------
def _tarjan_sccs_topo(nodes: list[str], adj: dict[str, set[str]]) -> list[list[str]]:
    index_counter = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    sccs: list[list[str]] = []

    # Iterative Tarjan to avoid recursion limit on deep chains (e.g. 41+ inverters)
    for start in nodes:
        if start in indices:
            continue
        call_stack: list[tuple[str, list[str], int]] = [(start, sorted(adj.get(start, ())), 0)]
        indices[start] = lowlink[start] = index_counter
        index_counter += 1
        stack.append(start)
        on_stack.add(start)

        while call_stack:
            v, nbrs, idx = call_stack[-1]
            if idx < len(nbrs):
                call_stack[-1] = (v, nbrs, idx + 1)
                w = nbrs[idx]
                if w not in indices:
                    indices[w] = lowlink[w] = index_counter
                    index_counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, sorted(adj.get(w, ())), 0))
                elif w in on_stack:
                    lowlink[v] = min(lowlink[v], indices[w])
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[v])
                if lowlink[v] == indices[v]:
                    comp: list[str] = []
                    while True:
                        w = stack.pop()
                        on_stack.remove(w)
                        comp.append(w)
                        if w == v:
                            break
                    sccs.append(comp)

    # Tarjan emits sinks first -> reverse for sources-to-sinks topological order
    sccs.reverse()
    return sccs


# ---------------------------------------------------------------------------
# Netlist Compiler (shared by ERC, Simulator, and Wiring Exporter)
# ---------------------------------------------------------------------------
class _CompiledNetlist:
    def __init__(self, raw_netlist: dict[str, Any]):
        self.netlist = normalize_netlist(raw_netlist)
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.package_errors: list[str] = []

        self.comps: dict[str, dict[str, Any]] = {}
        self.comp_chips: dict[str, dict[str, Any]] = {}
        self.phys_packages: dict[str, dict[str, Any]] = {}  # phys_id -> {"chip": name, "units": {unit: cid}}
        self.inputs: dict[str, dict[str, Any]] = {
            inp["name"]: inp for inp in self.netlist["inputs"] if inp.get("name")
        }
        self.outputs: list[dict[str, Any]] = self.netlist["outputs"]

        self.node_to_net: dict[str, str] = {}
        self.net_nodes: dict[str, list[str]] = {}
        self.pin_meta: dict[str, dict[str, Any]] = {}  # "U1A.D" -> resolved info
        self.explicit_power_pins: list[tuple[str, str, str, dict[str, Any]]] = []  # (net, cid, pname, meta)
        self.phys_pin_to_net: dict[tuple[str, int], str] = {}
        self._pin_net_cache: dict[tuple[str, str], str | None] = {}

        self._compile()

    def _compile(self) -> None:
        # 1. Validate components & physical package integrity
        for c in self.netlist["components"]:
            cid = c["id"]
            if not cid:
                self.errors.append("存在缺少 id 的器件条目")
                continue
            if cid in self.comps:
                msg = f"重复的器件编号 (Duplicate component ID): {cid}"
                self.errors.append(msg)
                self.package_errors.append(msg)
                continue
            chip = get_chip(c["chip"])
            if chip is None:
                msg = f"未知芯片型号: {cid} ({c['chip']})"
                self.errors.append(msg)
                self.package_errors.append(msg)
                continue
            unit = c["unit"]
            if unit not in chip["units"]:
                msg = (
                    f"芯片 {cid} ({chip['name']}) 不存在单元 '{unit}'，"
                    f"可用单元: {list(chip['units'].keys())}"
                )
                self.errors.append(msg)
                self.package_errors.append(msg)
                continue

            # Physical package consistency checks (non-peripherals)
            if chip["category"] != "peripheral":
                phys_id, suffix = split_comp_id(cid)
                if suffix and suffix != unit:
                    msg = (
                        f"器件编号后缀与单元不一致: {cid} 的后缀为 '{suffix}'，"
                        f"但显式 unit 为 '{unit}'"
                    )
                    self.errors.append(msg)
                    self.package_errors.append(msg)
                    continue
                if phys_id in self.phys_packages:
                    pkg = self.phys_packages[phys_id]
                    if pkg["chip"] != chip["name"]:
                        msg = (
                            f"物理封装型号冲突: {phys_id} 同时被定义为 "
                            f"{pkg['chip']} 与 {chip['name']} ({cid})"
                        )
                        self.errors.append(msg)
                        self.package_errors.append(msg)
                        continue
                    if unit in pkg["units"]:
                        msg = (
                            f"物理封装单元重复占用: {phys_id} ({chip['name']}) 的单元 {unit} "
                            f"已被 {pkg['units'][unit]} 占用，无法再分配给 {cid}"
                        )
                        self.errors.append(msg)
                        self.package_errors.append(msg)
                        continue
                    pkg["units"][unit] = cid
                else:
                    self.phys_packages[phys_id] = {
                        "chip": chip["name"],
                        "units": {unit: cid},
                    }

            self.comps[cid] = c
            self.comp_chips[cid] = chip

        # 2. Merge nets by name and validate nodes
        merged: dict[str, list[str]] = {}
        for idx, rn in enumerate(self.netlist["nets"]):
            nname = rn["name"] or f"NET_{idx}"
            if nname not in merged:
                merged[nname] = []
            for nd in rn["nodes"]:
                if nd not in merged[nname]:
                    merged[nname].append(nd)

        parent: dict[str, str] = {nm: nm for nm in merged}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra == rb:
                return
            if ra in ("VCC", "GND"):
                parent[rb] = ra
            elif rb in ("VCC", "GND"):
                parent[ra] = rb
            else:
                parent[rb] = ra

        for nname, nodes in merged.items():
            pwr_name = normalize_power_name(nname)
            if pwr_name in ("VCC", "GND") and pwr_name not in parent:
                parent[pwr_name] = pwr_name
            for nd in nodes:
                pwr = normalize_power_name(nd)
                if pwr is not None:
                    if pwr not in parent:
                        parent[pwr] = pwr
                    union(nname, pwr)

        seen_pin_net: dict[str, str] = {}
        for nname, nodes in merged.items():
            for nd in nodes:
                if normalize_power_name(nd) is not None:
                    continue
                if nd in self.inputs:
                    if nd in seen_pin_net and find(seen_pin_net[nd]) != find(nname):
                        self.warnings.append(
                            f"输入端 {nd} 同时出现在网络 {seen_pin_net[nd]} 与 {nname}，已按同一电气网络合并"
                        )
                        union(seen_pin_net[nd], nname)
                    seen_pin_net[nd] = nname
                    continue
                if "." in nd:
                    cid, pname = nd.split(".", 1)
                    if cid not in self.comps:
                        if cid not in {c["id"] for c in self.netlist["components"]}:
                            self.errors.append(f"网络 {nname} 引用了未知器件引脚: {nd}")
                        continue
                    info = resolve_pin(self.comps[cid], pname)
                    if info is None:
                        hint = resolve_pin_error_hint(self.comps[cid], pname)
                        extra = f"（提示：{hint}）" if hint else ""
                        self.errors.append(
                            f"网络 {nname} 引用了未知或不匹配的引脚: {nd} "
                            f"(芯片 {self.comp_chips[cid]['name']} 单元 {self.comps[cid]['unit']}){extra}"
                        )
                        continue
                    canon_nd = f"{cid}.{info['pin_name']}"
                    self.pin_meta[canon_nd] = info
                    if canon_nd in seen_pin_net and find(seen_pin_net[canon_nd]) != find(nname):
                        self.errors.append(
                            f"引脚 {canon_nd} 被错误地同时接到不同网络: {seen_pin_net[canon_nd]} 与 {nname}"
                        )
                        union(seen_pin_net[canon_nd], nname)
                    seen_pin_net[canon_nd] = nname
                    phys_id, _ = split_comp_id(cid)
                    if self.comp_chips[cid]["category"] != "peripheral":
                        pkey = (phys_id, info["pin"])
                        if pkey in self.phys_pin_to_net:
                            prev_n = self.phys_pin_to_net[pkey]
                            if find(prev_n) != find(nname):
                                self.warnings.append(
                                    f"物理封装 {phys_id} 的第 {info['pin']} 脚({info['pin_name']}) "
                                    f"在不同单元中连接到 {prev_n} 与 {nname}，已按物理引脚短路合并"
                                )
                                union(prev_n, nname)
                        else:
                            self.phys_pin_to_net[pkey] = nname
                    continue
                self.errors.append(
                    f"网络 {nname} 包含无法识别的节点 '{nd}' (既不是电源、输入端，也不是 器件.引脚)"
                )

        merged.setdefault("VCC", ["VCC"])
        merged.setdefault("GND", ["GND"])
        parent.setdefault("VCC", "VCC")
        parent.setdefault("GND", "GND")

        root_nodes: dict[str, list[str]] = defaultdict(list)
        for nname, nodes in merged.items():
            root = find(nname)
            for nd in nodes:
                canon_nd = nd
                pwr = normalize_power_name(nd)
                if pwr is not None:
                    canon_nd = pwr
                elif "." in nd and nd not in self.inputs:
                    cid, pname = nd.split(".", 1)
                    if cid in self.comps:
                        info = resolve_pin(self.comps[cid], pname)
                        if info is not None:
                            canon_nd = f"{cid}.{info['pin_name']}"
                if canon_nd not in root_nodes[root]:
                    root_nodes[root].append(canon_nd)

        self.net_nodes = dict(root_nodes)
        for nname, nodes in self.net_nodes.items():
            for nd in nodes:
                self.node_to_net[nd] = nname

        # Record explicit power/ground pin bindings after final union-find root resolution
        self.explicit_power_pins = []
        for nd, nname in self.node_to_net.items():
            if "." in nd and nd in self.pin_meta:
                meta = self.pin_meta[nd]
                if meta["dir"] in ("pwr", "gnd"):
                    cid, pname = nd.split(".", 1)
                    self.explicit_power_pins.append((nname, cid, pname, meta))

        self.phys_pin_to_net = {}
        for nd, nname in self.node_to_net.items():
            if "." in nd and nd in self.pin_meta:
                cid = nd.split(".", 1)[0]
                phys_id, _ = split_comp_id(cid)
                if self.comp_chips[cid]["category"] != "peripheral":
                    self.phys_pin_to_net[(phys_id, self.pin_meta[nd]["pin"])] = nname

        for inp_name in self.inputs:
            if inp_name not in self.node_to_net:
                self.net_nodes.setdefault(inp_name, [inp_name])
                self.node_to_net[inp_name] = inp_name

    def get_pin_net(self, cid: str, pin_name: str) -> str | None:
        ckey = (cid, pin_name)
        if ckey in self._pin_net_cache:
            return self._pin_net_cache[ckey]
        res: str | None = None
        nd = f"{cid}.{pin_name}"
        if nd in self.node_to_net:
            res = self.node_to_net[nd]
        elif cid in self.comps and self.comp_chips[cid]["category"] != "peripheral":
            info = resolve_pin(self.comps[cid], pin_name)
            if info is not None:
                phys_id, _ = split_comp_id(cid)
                res = self.phys_pin_to_net.get((phys_id, info["pin"]))
        self._pin_net_cache[ckey] = res
        return res


# ---------------------------------------------------------------------------
# Electrical Rules Check (ERC)
# ---------------------------------------------------------------------------
def _res_reaches_rail(cn: _CompiledNetlist, start_net: str, target_rail: str) -> bool:
    """BFS over RES components to check if start_net has a resistive path to target_rail."""
    visited = {start_net}
    q = deque([start_net])
    while q:
        cur = q.popleft()
        for nd in cn.net_nodes.get(cur, []):
            if nd not in cn.pin_meta:
                continue
            cid, pname = nd.split(".", 1)
            if cn.comp_chips[cid]["name"] != "RES":
                continue
            other = "P2" if pname == "P1" else "P1"
            onet = cn.get_pin_net(cid, other)
            if onet == target_rail:
                return True
            if onet and onet not in visited:
                visited.add(onet)
                q.append(onet)
    return False


def _res_reaches_driver(
    cn: _CompiledNetlist,
    start_net: str,
    net_info: dict[str, dict[str, Any]],
) -> bool:
    """BFS over RES components to check if start_net is fed by any external driver."""
    visited = {start_net}
    q = deque([start_net])
    while q:
        cur = q.popleft()
        for nd in cn.net_nodes.get(cur, []):
            if nd not in cn.pin_meta:
                continue
            cid, pname = nd.split(".", 1)
            if cn.comp_chips[cid]["name"] != "RES":
                continue
            other = "P2" if pname == "P1" else "P1"
            onet = cn.get_pin_net(cid, other)
            if onet and onet not in visited:
                oi = net_info.get(onet, {})
                if (
                    oi.get("has_vcc")
                    or oi.get("has_gnd")
                    or oi.get("inputs")
                    or oi.get("totem_outs")
                    or oi.get("od_outs")
                    or oi.get("tri_outs")
                    or oi.get("sw_bound")
                    or oi.get("has_pullup")
                ):
                    return True
                visited.add(onet)
                q.append(onet)
    return False


def _sw_binding_value(cn: _CompiledNetlist, cid: str) -> int | None:
    """Return fixed 0/1 value for SW component if bound via value, else None."""
    val = str(cn.comps[cid].get("value") or "").strip().upper()
    if val in ("0", "LOW", "GND", "OFF"):
        return 0
    if val in ("1", "HIGH", "VCC", "ON"):
        return 1
    return None


def check_erc(netlist: dict[str, Any]) -> dict[str, Any]:
    """Run electrical rules check on a netlist.

    Returns {"ok": bool, "errors": list[str], "warnings": list[str],
             "diagnostics": list[dict], "incomplete_count": int, "conflict_count": int,
             "unresolved_outputs": list[str]}.
    """
    cn = _CompiledNetlist(netlist)
    errors = list(cn.errors)
    warnings = list(cn.warnings)
    diagnostics: list[dict[str, Any]] = []
    for ce in cn.errors:
        ce_s = str(ce)
        code = "PIN_MULTI_NET" if "同时接到不同网络" in ce_s else ("INVALID_CHIP_OR_PIN" if ("未知" in ce_s or "不存在" in ce_s) else "NETLIST_ERROR")
        diagnostics.append({"severity": "error", "category": "conflict", "code": code, "message": ce_s})
    for cw in cn.warnings:
        diagnostics.append({"severity": "warning", "category": "warning", "code": "NETLIST_WARNING", "message": str(cw)})

    def _add_err(code: str, category: str, msg: str, **extra: Any) -> None:
        errors.append(msg)
        rec: dict[str, Any] = {"severity": "error", "category": category, "code": code, "message": msg}
        if extra:
            rec.update(extra)
        diagnostics.append(rec)

    def _add_warn(code: str, category: str, msg: str, **extra: Any) -> None:
        warnings.append(msg)
        rec: dict[str, Any] = {"severity": "warning", "category": category, "code": code, "message": msg}
        if extra:
            rec.update(extra)
        diagnostics.append(rec)

    if not cn.comps:
        _add_err("EMPTY_COMPONENTS", "conflict", "网表中没有有效器件 (components 为空)")
        return {
            "ok": False,
            "errors": errors,
            "warnings": warnings,
            "diagnostics": diagnostics,
            "incomplete_count": 0,
            "conflict_count": len(errors),
            "unresolved_outputs": [],
        }

    # Check reversed / invalid explicit power & ground pin bindings
    pwr_flagged_pins: set[tuple[str, str]] = set()
    for net, cid, pname, meta in cn.explicit_power_pins:
        if meta["dir"] == "pwr" and net != "VCC":
            pwr_flagged_pins.add((cid, pname))
            _add_err(
                "POWER_POLARITY_ERROR",
                "conflict",
                f"电源脚接错: {cid}.{pname} ({meta['chip']} 第{meta['pin']}脚) 应接 VCC，实际连接到 '{net}'",
                component=cid,
                pin=pname,
                net=net,
            )
        elif meta["dir"] == "gnd" and net != "GND":
            pwr_flagged_pins.add((cid, pname))
            _add_err(
                "POWER_POLARITY_ERROR",
                "conflict",
                f"接地脚接错: {cid}.{pname} ({meta['chip']} 第{meta['pin']}脚) 应接 GND，实际连接到 '{net}'",
                component=cid,
                pin=pname,
                net=net,
            )

    # Check 74HC245 static direction & enable per instance
    h245_state: dict[str, str] = {}  # cid -> "disabled"|"a2b"|"b2a"|"dynamic"
    for cid, comp in cn.comps.items():
        if cn.comp_chips[cid]["name"] != "74HC245":
            continue
        oe_net = cn.get_pin_net(cid, "OE_N")
        dir_net = cn.get_pin_net(cid, "DIR")
        if oe_net == "VCC":
            h245_state[cid] = "disabled"
        elif oe_net == "GND" and dir_net == "VCC":
            h245_state[cid] = "a2b"
        elif oe_net == "GND" and dir_net == "GND":
            h245_state[cid] = "b2a"
        else:
            h245_state[cid] = "dynamic"

    # Classify drivers per net (direction-aware for 74HC245 & open-drain for 74HC48 BI_RBO_N)
    def _classify_net(nname: str) -> dict[str, Any]:
        nodes = cn.net_nodes.get(nname, [])
        has_vcc = nname == "VCC" or any(normalize_power_name(x) == "VCC" for x in nodes)
        has_gnd = nname == "GND" or any(normalize_power_name(x) == "GND" for x in nodes)
        inputs = [x for x in nodes if x in cn.inputs]
        totem_outs: list[str] = []
        od_outs: list[str] = []
        tri_outs: list[str] = []
        sw_bound: list[str] = []
        has_pullup = False
        has_res_to_vcc = False
        has_res_to_gnd = False
        inouts: list[str] = []
        bi_rbo_pins: list[str] = []

        for nd in nodes:
            if "." not in nd or nd not in cn.pin_meta:
                continue
            cid, pname = nd.split(".", 1)
            chip = cn.comp_chips[cid]
            meta = cn.pin_meta[nd]
            cname = chip["name"]
            if cname == "PULLUP":
                has_pullup = True
            elif cname == "SW":
                if _sw_binding_value(cn, cid) is not None or inputs or cid in cn.inputs:
                    sw_bound.append(nd)
            elif cname == "RES":
                other_pin = "P2" if pname == "P1" else "P1"
                other_net = cn.get_pin_net(cid, other_pin)
                if other_net == "VCC":
                    has_res_to_vcc = True
                elif other_net == "GND":
                    has_res_to_gnd = True
            elif cname == "74HC48" and pname == "BI_RBO_N":
                # Open-collector / wired-AND ripple blanking pin (can drive low or act as input)
                bi_rbo_pins.append(nd)
            elif cname == "74HC245" and pname[0] in ("A", "B") and pname[1:].isdigit():
                st = h245_state.get(cid, "dynamic")
                side = pname[0]
                if st == "a2b" and side == "B":
                    tri_outs.append(nd)
                elif st == "b2a" and side == "A":
                    tri_outs.append(nd)
                elif st == "dynamic":
                    inouts.append(nd)
                # When side is active input or disabled, do NOT count as a driver!
            elif meta["dir"] == "out":
                otype = chip["output_type"]
                if otype == "open_drain":
                    od_outs.append(nd)
                elif otype == "tristate":
                    tri_outs.append(nd)
                elif otype == "totem":
                    totem_outs.append(nd)
                else:
                    inouts.append(nd)
            elif meta["dir"] == "inout":
                inouts.append(nd)

        return {
            "has_vcc": has_vcc,
            "has_gnd": has_gnd,
            "inputs": inputs,
            "totem_outs": totem_outs,
            "od_outs": od_outs,
            "tri_outs": tri_outs,
            "sw_bound": sw_bound,
            "inouts": inouts,
            "bi_rbo_pins": bi_rbo_pins,
            "has_pullup": has_pullup,
            "has_res_to_vcc": has_res_to_vcc,
            "has_res_to_gnd": has_res_to_gnd,
        }

    net_info = {nm: _classify_net(nm) for nm in cn.net_nodes}

    # Check VCC shorted to GND
    if "VCC" in cn.net_nodes and "GND" in cn.net_nodes:
        if "GND" in set(cn.net_nodes["VCC"]) or "VCC" in set(cn.net_nodes["GND"]):
            _add_err("POWER_SHORT", "conflict", "电源短路严重错误：VCC 与 GND 直接相连！")

    # Check output conflicts & open-drain pull-ups
    for nname, info in net_info.items():
        if info["has_vcc"] and info["has_gnd"]:
            _add_err("POWER_SHORT", "conflict", f"网络 {nname} 同时连接 VCC 与 GND，发生电源短路！", net=nname)
        if len(info["totem_outs"]) > 1:
            _add_err(
                "TOTEM_OUTPUT_SHORT",
                "conflict",
                f"推挽输出短路冲突：网络 {nname} 上连接了多个推挽输出 {info['totem_outs']}",
                net=nname,
                drivers=info["totem_outs"],
            )
        if info["totem_outs"] and (info["has_vcc"] or info["has_gnd"]):
            rail = "VCC" if info["has_vcc"] else "GND"
            _add_err(
                "TOTEM_SHORT_RAIL",
                "conflict",
                f"推挽输出直接短接电源：网络 {nname} 上 {info['totem_outs']} 直接连到 {rail}",
                net=nname,
            )
        if info["totem_outs"] and info["od_outs"]:
            _add_err(
                "OUTPUT_TYPE_CONFLICT",
                "conflict",
                f"输出类型冲突：网络 {nname} 同时存在推挽输出 {info['totem_outs']} 与开漏输出 {info['od_outs']}",
                net=nname,
            )
        if info["totem_outs"] and info["tri_outs"]:
            _add_err(
                "OUTPUT_TYPE_CONFLICT",
                "conflict",
                f"输出类型冲突：网络 {nname} 同时存在推挽输出 {info['totem_outs']} 与三态输出 {info['tri_outs']}",
                net=nname,
            )
        if info["totem_outs"] and info["inputs"]:
            _add_err(
                "DRIVER_CONFLICT",
                "conflict",
                f"驱动冲突：网络 {nname} 同时被外部输入 {info['inputs']} 与芯片输出 {info['totem_outs']} 强驱动",
                net=nname,
            )
        if info["od_outs"] and info["has_vcc"]:
            _add_err(
                "OD_SHORT_VCC",
                "conflict",
                f"开漏输出 {info['od_outs']} 不能直接短接 VCC（导通时会电源对地短路），请串联上拉电阻(4.7kΩ~10kΩ)",
                net=nname,
            )
        # Open-drain pull-up requirement: ONLY PULLUP or resistive path to VCC (NOT arbitrary LED!)
        if info["od_outs"] and not (
            info["has_pullup"] or info["has_res_to_vcc"] or _res_reaches_rail(cn, nname, "VCC")
        ):
            _add_warn(
                "OD_MISSING_PULLUP",
                "warning",
                f"开漏输出缺少上拉：网络 {nname} 上的开漏输出 {info['od_outs']} 未检测到上拉电阻(PULLUP/RES→VCC)，输出高电平时将处于浮空态",
                net=nname,
            )
        if len(info["tri_outs"]) > 1:
            _add_warn(
                "TRISTATE_BUS_NOTICE",
                "warning",
                f"三态总线提醒：网络 {nname} 挂接了多个三态输出 {info['tri_outs']}，请确保任意时刻最多仅一路使能(OE有效)",
                net=nname,
            )
        if info["tri_outs"] and (info["has_vcc"] or info["has_gnd"]):
            rail = "VCC" if info["has_vcc"] else "GND"
            _add_warn(
                "TRISTATE_RAIL_RISK",
                "warning",
                f"三态输出 {info['tri_outs']} 直接连到 {rail}，使能后可能产生短路风险",
                net=nname,
            )

    # Check unbound SW components
    for cid, comp in cn.comps.items():
        if cn.comp_chips[cid]["name"] != "SW":
            continue
        net = cn.get_pin_net(cid, "OUT")
        ninfo = net_info.get(net, {}) if net else {}
        if _sw_binding_value(cn, cid) is None and not ninfo.get("inputs") and cid not in cn.inputs:
            _add_warn(
                "UNBOUND_SWITCH",
                "warning",
                f"开关元件 {cid} 未绑定输入信号或固定电平 value ('0'/'1')，仿真中不会主动驱动网络",
                component=cid,
            )

    # Helper to test if a net has any valid driver
    def _net_has_driver(net: str) -> bool:
        ninfo = net_info.get(net, {})
        if (
            ninfo.get("has_vcc")
            or ninfo.get("has_gnd")
            or ninfo.get("inputs")
            or ninfo.get("totem_outs")
            or ninfo.get("od_outs")
            or ninfo.get("tri_outs")
            or ninfo.get("sw_bound")
            or ninfo.get("inouts")
            or ninfo.get("has_pullup")
            or ninfo.get("has_res_to_vcc")
            or ninfo.get("has_res_to_gnd")
        ):
            return True
        return _res_reaches_driver(cn, net, net_info)

    # Check floating CMOS inputs (including active input side of 74HC245!)
    for cid, comp in cn.comps.items():
        chip = cn.comp_chips[cid]
        if chip["category"] == "peripheral":
            continue
        cname = chip["name"]
        unit_pins = chip["units"][comp["unit"]]
        for pname, pmeta in unit_pins.items():
            is_required_input = pmeta["dir"] == "in"
            if cname == "74HC245" and pname[0] in ("A", "B") and pname[1:].isdigit():
                st = h245_state.get(cid, "dynamic")
                if (st == "a2b" and pname[0] == "A") or (st == "b2a" and pname[0] == "B"):
                    is_required_input = True
            if not is_required_input:
                continue
            net = cn.get_pin_net(cid, pname)
            if net is None:
                _add_err(
                    "FLOATING_INPUT",
                    "incomplete",
                    f"CMOS输入悬空(Floating Input): {cid}.{pname} ({cname} 第{pmeta['pin']}脚) 未连接任何网络",
                    component=cid,
                    pin=pname,
                )
                continue
            if not _net_has_driver(net):
                hint = ""
                for port in cn.inputs:
                    if port.casefold() == net.casefold() and port not in cn.net_nodes.get(net, []):
                        example = json.dumps({"net": net, "nodes": [port]}, ensure_ascii=False, separators=(",", ":"))
                        hint = (f"（网络 '{net}' 与已声明外部输入端口 '{port}' 同名，但 nodes 中未包含端口 '{port}' 本身；"
                                f"请在 connect 中加入节点 '{port}'，如 {example}）")
                        break
                _add_err(
                    "UNDRIVEN_INPUT",
                    "incomplete",
                    f"CMOS输入无驱动源: {cid}.{pname} 所在的网络 '{net}' 没有任何输入/电源/输出驱动{hint}",
                    component=cid,
                    pin=pname,
                    net=net,
                )

    # Peripheral contract checks (SEG7_CC / SEG7_CA displays must have COM and segments connected!)
    for cid, comp in cn.comps.items():
        chip = cn.comp_chips[cid]
        cname = chip["name"]
        if cname in ("SEG7_CC", "SEG7_CA"):
            com_net = cn.get_pin_net(cid, "COM")
            if com_net is None:
                exp_rail = "GND" if cname == "SEG7_CC" else "VCC"
                _add_err(
                    "DISPLAY_COM_MISSING",
                    "incomplete",
                    f"数码管公共端未连接: {cid}.COM ({cname}) 未连接，应接 {exp_rail}",
                    component=cid,
                    pin="COM",
                )
            elif cname == "SEG7_CC" and com_net == "VCC" and (cid, "COM") not in pwr_flagged_pins:
                _add_err(
                    "DISPLAY_COM_WRONG_RAIL",
                    "conflict",
                    f"数码管极性错误: {cid}.COM (SEG7_CC 共阴极) 误接至 VCC，应接 GND",
                    component=cid,
                    pin="COM",
                    net=com_net,
                )
            elif cname == "SEG7_CA" and com_net == "GND" and (cid, "COM") not in pwr_flagged_pins:
                _add_err(
                    "DISPLAY_COM_WRONG_RAIL",
                    "conflict",
                    f"数码管极性错误: {cid}.COM (SEG7_CA 共阳极) 误接至 GND，应接 VCC",
                    component=cid,
                    pin="COM",
                    net=com_net,
                )
            unconn_segs = [s for s in _SEG_NAMES if cn.get_pin_net(cid, s) is None]
            undriven_segs = [
                s for s in _SEG_NAMES
                if (seg_net := cn.get_pin_net(cid, s)) is not None and not _net_has_driver(seg_net)
            ]
            if len(unconn_segs) == len(_SEG_NAMES):
                _add_err(
                    "DISPLAY_SEGMENTS_MISSING",
                    "incomplete",
                    f"数码管段引脚全部悬空: {cid} ({cname}) 的 a~g 均未连接任何驱动网络",
                    component=cid,
                )
            elif len(unconn_segs) + len(undriven_segs) == len(_SEG_NAMES):
                _add_err(
                    "DISPLAY_SEGMENTS_UNDRIVEN",
                    "incomplete",
                    f"数码管段引脚全部无驱动源: {cid} ({cname}) 的 a~g 未连接任何有效驱动源（空网/悬空）",
                    component=cid,
                )
            else:
                if unconn_segs:
                    _add_warn(
                        "DISPLAY_SEGMENTS_PARTIAL",
                        "warning",
                        f"数码管 {cid} ({cname}) 有 {len(unconn_segs)} 个段引脚未连接: {', '.join(unconn_segs)}",
                        component=cid,
                    )
                if undriven_segs:
                    _add_err(
                        "DISPLAY_SEGMENTS_UNDRIVEN",
                        "incomplete",
                        f"数码管段引脚无驱动源: {cid} ({cname}) 的 {', '.join(undriven_segs)} 所连网络没有有效驱动源",
                        component=cid,
                    )

    # Specific chip & universal static semantic checks
    dff_units: list[str] = []
    has_edge_seq = False
    has_48 = False
    has_seg_ca = False
    has_xor = False
    for cid, comp in cn.comps.items():
        cname = cn.comp_chips[cid]["name"]
        if cname in EDGE_SEQ_CHIPS:
            has_edge_seq = True
            clk_net = cn.get_pin_net(cid, "CLK")
            for node in cn.net_nodes.get(clk_net, []):
                source, _, pin = node.partition(".")
                if source == cid or node not in cn.pin_meta:
                    continue
                chip = cn.comp_chips[source]["name"]
                if (chip, pin) == ("74HC161", "RCO"):
                    timing = "RCO 在进入 Q=15 时上升，后级上升沿会早一拍；建议共钟 ENP/ENT 级联或反相 RCO。"
                elif chip == "74HC191" and pin in ("RCO_N", "MAX_MIN"):
                    timing = "MAX_MIN 表示终值，RCO_N 在使能终值的低时钟相产生低脉冲；请核对边沿，优先共钟 CTEN_N 级联以避免毛刺。"
                else:
                    continue
                _add_warn("CARRY_DRIVES_CLOCK", "semantic_warning",
                          f"{node} ({chip}) 直接驱动 {cid}.CLK：{timing}",
                          component=cid, pin="CLK", net=clk_net)
            if clk_net in ("VCC", "GND"):
                _add_warn(
                    "CLOCK_CONSTANT",
                    "semantic_warning",
                    f"静态语义告警: {cid} ({cname}) 的时钟脚 CLK 直接接常量 {clk_net}，不会产生时钟边沿",
                    component=cid,
                    pin="CLK",
                    net=clk_net,
                )
        if cname == "74HC191":
            if cn.get_pin_net(cid, "CTEN_N") == "VCC":
                _add_warn(
                    "COUNTER_DISABLED",
                    "semantic_warning",
                    f"静态语义告警: {cid} (74HC191) 的低有效计数使能 CTEN_N 接到了 VCC，计数器被永久禁止计数（正常计数应接 GND 或低有效进位信号）",
                    component=cid,
                    pin="CTEN_N",
                    net="VCC",
                )
            if cn.get_pin_net(cid, "LOAD_N") == "GND":
                _add_warn(
                    "LOAD_STUCK_ACTIVE",
                    "semantic_warning",
                    f"静态语义告警: {cid} (74HC191) 的低有效异步置数端 LOAD_N 永久接 GND，无法正常计数（常态应接 VCC 或低有效反馈译码输出）",
                    component=cid,
                    pin="LOAD_N",
                    net="GND",
                )
        if cname == "74HC161":
            if cn.get_pin_net(cid, "ENP") == "GND" or cn.get_pin_net(cid, "ENT") == "GND":
                _add_warn(
                    "COUNTER_DISABLED",
                    "semantic_warning",
                    f"静态语义告警: {cid} (74HC161) 的高有效计数使能 ENP/ENT 接到了 GND，计数器被永久禁止计数（正常计数应接 VCC 或高有效使能）",
                    component=cid,
                )
            if cn.get_pin_net(cid, "CLR_N") == "GND":
                _add_warn(
                    "RESET_STUCK_ACTIVE",
                    "semantic_warning",
                    f"静态语义告警: {cid} (74HC161) 的低有效异步清零端 CLR_N 永久接 GND，输出将被一直清零",
                    component=cid,
                    pin="CLR_N",
                    net="GND",
                )
            if cn.get_pin_net(cid, "LD_N") == "GND":
                _add_warn(
                    "LOAD_STUCK_ACTIVE",
                    "semantic_warning",
                    f"静态语义告警: {cid} (74HC161) 的低有效同步置数端 LD_N 永久接 GND，每拍时钟都将重复置数",
                    component=cid,
                    pin="LD_N",
                    net="GND",
                )
        if cname == "74HC194":
            if cn.get_pin_net(cid, "CLR_N") == "GND":
                _add_warn(
                    "RESET_STUCK_ACTIVE",
                    "semantic_warning",
                    f"静态语义告警: {cid} (74HC194) 的低有效清零端 CLR_N 永久接 GND，移位寄存器将被一直清零",
                    component=cid,
                    pin="CLR_N",
                    net="GND",
                )
            if cn.get_pin_net(cid, "S0") == "GND" and cn.get_pin_net(cid, "S1") == "GND":
                out_nets_194 = {cn.get_pin_net(cid, p) for p in ("Q0", "Q1", "Q2", "Q3")}
                ext_out_nets = {str(o.get("net") or "") for o in (cn.netlist.get("outputs") or []) if isinstance(o, dict)}
                if any(n and (n in ext_out_nets or len(cn.net_nodes.get(n) or []) >= 2) for n in out_nets_194):
                    _add_warn(
                        "SHIFT_REG_HOLD_LOCKED",
                        "semantic_warning",
                        f"静态语义告警: {cid} (74HC194) 的模式端 S1/S0 永久接 GND，移位寄存器在未清零时将一直处于保持态（不会移位或并行置数）",
                        component=cid,
                        pin="S0",
                        net="GND",
                    )
        if cname in ("74HC151", "74HC153"):
            if cn.get_pin_net(cid, "E_N") == "VCC":
                out_pins_mux = ("Y", "Y_N") if cname == "74HC151" else ("Y",)
                out_nets_mux = {cn.get_pin_net(cid, p) for p in out_pins_mux}
                ext_out_nets = {str(o.get("net") or "") for o in (cn.netlist.get("outputs") or []) if isinstance(o, dict)}
                if any(n and (n in ext_out_nets or len(cn.net_nodes.get(n) or []) >= 2) for n in out_nets_mux):
                    fixed_desc = "输出 Y 恒为 0、Y_N 恒为 1" if cname == "74HC151" else "输出 Y 恒为 0"
                    _add_warn(
                        "MUX_DISABLED",
                        "semantic_warning",
                        f"静态语义告警: {cid} ({cname}) 的低有效使能端 E_N 永久接 VCC，芯片被禁用，{fixed_desc}（正常使能应接 GND 或低有效使能信号）",
                        component=cid,
                        pin="E_N",
                        net="VCC",
                    )
        if cname == "74HC138":
            bad_en_138 = []
            if cn.get_pin_net(cid, "G1") == "GND":
                bad_en_138.append("G1=GND")
            if cn.get_pin_net(cid, "G2A_N") == "VCC":
                bad_en_138.append("G2A_N=VCC")
            if cn.get_pin_net(cid, "G2B_N") == "VCC":
                bad_en_138.append("G2B_N=VCC")
            if bad_en_138:
                out_nets_138 = {cn.get_pin_net(cid, f"Y{i}_N") for i in range(8)}
                ext_out_nets = {str(o.get("net") or "") for o in (cn.netlist.get("outputs") or []) if isinstance(o, dict)}
                if any(n and (n in ext_out_nets or len(cn.net_nodes.get(n) or []) >= 2) for n in out_nets_138):
                    _add_warn(
                        "DECODER_DISABLED",
                        "semantic_warning",
                        f"静态语义告警: {cid} (74HC138) 的使能端永久无效（{', '.join(bad_en_138)}），全部输出 Y0_N..Y7_N 恒为 1（正常使能需 G1=VCC 且 G2A_N=G2B_N=GND）",
                        component=cid,
                    )
        if cname in ("74HC374", "74HC573"):
            if cn.get_pin_net(cid, "OE_N") == "VCC":
                out_nets_tri = {cn.get_pin_net(cid, f"Q{i}") for i in range(8)}
                ext_out_nets = {str(o.get("net") or "") for o in (cn.netlist.get("outputs") or []) if isinstance(o, dict)}
                if any(n and (n in ext_out_nets or len(cn.net_nodes.get(n) or []) >= 2) for n in out_nets_tri):
                    _add_warn(
                        "OUTPUT_DISABLED_HIGH_Z",
                        "semantic_warning",
                        f"静态语义告警: {cid} ({cname}) 的低有效输出使能端 OE_N 永久接 VCC，输出 Q0..Q7 将永久处于高阻态 Z（内部寄存/锁存并未停止，如需对外输出请将 OE_N 接 GND 或有效使能）",
                        component=cid,
                        pin="OE_N",
                        net="VCC",
                    )
        if cname == "74HC74":
            dff_units.append(cid)
            pre_net = cn.get_pin_net(cid, "PRE_N")
            clr_net = cn.get_pin_net(cid, "CLR_N")
            if pre_net == "GND" and clr_net == "GND":
                _add_err(
                    "ILLEGAL_CONTROL_STATE",
                    "conflict",
                    f"非法控制态: {cid} (74HC74) 的 PRE_N 与 CLR_N 同时接 GND，导致 Q=Q_N=1 异常",
                    component=cid,
                )
            elif clr_net == "GND":
                _add_warn(
                    "RESET_STUCK_ACTIVE",
                    "semantic_warning",
                    f"静态语义告警: {cid} (74HC74) 的低有效清零端 CLR_N 永久接 GND，触发器输出 Q 将恒为 0",
                    component=cid,
                    pin="CLR_N",
                    net="GND",
                )
            elif pre_net == "GND":
                _add_warn(
                    "RESET_STUCK_ACTIVE",
                    "semantic_warning",
                    f"静态语义告警: {cid} (74HC74) 的低有效置位端 PRE_N 永久接 GND，触发器输出 Q 将恒为 1",
                    component=cid,
                    pin="PRE_N",
                    net="GND",
                )
        if cname == "74HC86":
            has_xor = True
        if cname == "74HC48":
            has_48 = True
        if cname == "SEG7_CA":
            has_seg_ca = True
        if cname == "CD4007":
            for sp in ("2SP", "2SN", "3SP", "3SN"):
                if sp in cn.comp_chips[cid]["units"][comp["unit"]]:
                    if cn.get_pin_net(cid, sp) is None:
                        _add_warn(
                            "CD4007_UNCONNECTED",
                            "warning",
                            f"CD4007 引脚 {cid}.{sp} 未连接，若使用该管子请接电源/地或外部MOS网络",
                            component=cid,
                            pin=sp,
                        )

    if has_48 and has_seg_ca:
        _add_warn(
            "DISPLAY_DECODER_POLARITY",
            "semantic_warning",
            "极性提示：检测到 74HC48 (高电平有效，适配共阴极) 与 SEG7_CA (共阳极数码管) 共存，请确认是否应换用 SEG7_CC",
        )

    # Only edge-triggered sequential ICs trigger missing-clock warning (NOT transparent 74HC573!)
    if has_edge_seq and not any(inp["kind"] == "clock" for inp in cn.netlist["inputs"]):
        _add_warn(
            "MISSING_CLOCK_INPUT",
            "semantic_warning",
            "时序电路提醒：存在边沿触发器/计数器/移位寄存器，但未声明 kind='clock' 的时钟输入",
        )

    # LFSR / feedback counter all-zero lockup warning
    if len(dff_units) >= 2:
        clr_reset_nets: list[str] = []
        pre_reset_count = 0
        for cid in dff_units:
            clr_net = cn.get_pin_net(cid, "CLR_N")
            pre_net = cn.get_pin_net(cid, "PRE_N")
            if clr_net and clr_net != "VCC":
                ni = net_info.get(clr_net, {})
                if any(cn.inputs[x]["kind"] in ("reset_n", "reset") for x in ni.get("inputs", [])) or (
                    clr_net.upper() in ("RST_N", "RESET_N", "CLR_N", "MR_N")
                ):
                    clr_reset_nets.append(clr_net)
            if pre_net and pre_net != "VCC":
                ni = net_info.get(pre_net, {})
                if any(cn.inputs[x]["kind"] in ("reset_n", "reset") for x in ni.get("inputs", [])) or (
                    pre_net.upper() in ("RST_N", "RESET_N", "PRE_N", "SET_N")
                ):
                    pre_reset_count += 1
        title_desc = (cn.netlist["title"] + " " + cn.netlist["description"]).upper()
        looks_like_lfsr = has_xor or ("LFSR" in title_desc) or ("伪随机" in title_desc) or ("M序列" in title_desc)
        if len(clr_reset_nets) == len(dff_units) and pre_reset_count == 0 and looks_like_lfsr:
            _add_warn(
                "LFSR_ALL_ZERO_RISK",
                "semantic_warning",
                "LFSR全0锁死风险：所有 74HC74 的 CLR_N 均接复位信号且无任何触发器通过 PRE_N 预置为1，复位后将陷入全0死锁态(建议至少将一个触发器的 PRE_N 接 RST_N、CLR_N 接 VCC)",
            )

    unresolved_outputs: list[str] = []
    for out in cn.outputs:
        onet = out["net"]
        if onet not in cn.net_nodes and onet not in cn.inputs:
            unresolved_outputs.append(f"{out['name']}->{onet}")
            _add_warn(
                "OUTPUT_UNDRIVEN",
                "unresolved",
                f"输出声明 '{out['name']}' 指向未定义的网络 '{onet}'",
                output=out["name"],
                net=onet,
            )
        elif onet in cn.net_nodes and not _net_has_driver(onet):
            unresolved_outputs.append(f"{out['name']}->{onet}(undriven)")
            _add_warn(
                "OUTPUT_UNDRIVEN",
                "unresolved",
                f"输出声明 '{out['name']}' 指向的网络 '{onet}' 没有任何有效驱动源",
                output=out["name"],
                net=onet,
            )

    incomplete_count = sum(1 for d in diagnostics if d.get("severity") == "error" and d.get("category") == "incomplete")
    conflict_count = sum(1 for d in diagnostics if d.get("severity") == "error" and d.get("category") != "incomplete")
    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "diagnostics": diagnostics,
        "incomplete_count": incomplete_count,
        "conflict_count": conflict_count,
        "unresolved_outputs": unresolved_outputs,
    }


# ---------------------------------------------------------------------------
# Topological / SCC 4-value Digital Simulator Engine
# ---------------------------------------------------------------------------
class _Simulator:
    def __init__(self, cn: _CompiledNetlist):
        self.cn = cn
        self.net_val: dict[str, int | str] = {}
        self.state: dict[str, dict[str, Any]] = {}
        self.prev_clk: dict[str, int | str] = {}
        self.converged: bool = True
        self.unconverged_nets: list[str] = []
        self.ever_unconverged: bool = False
        self.all_unconverged_nets: set[str] = set()
        self.ripple_error: str | None = None

        self._sccs: list[list[str]] = []
        self._self_loop_nets: set[str] = set()
        self._net_drivers: dict[str, list[str]] = defaultdict(list)
        self._res_edges: list[tuple[str, str]] = []
        self._build_eval_graph()
        self.init_state()

    def _build_eval_graph(self) -> None:
        """Build net dependency graph & Tarjan SCC evaluation schedule."""
        all_nets = list(self.cn.net_nodes.keys())
        adj: dict[str, set[str]] = {nm: set() for nm in all_nets}
        self._self_loop_nets = set()
        self._net_drivers = defaultdict(list)
        self._res_edges = []

        def _add_dep(src_nets: list[str | None], dst_nets: list[str | None], cid: str) -> None:
            for dn in dst_nets:
                if dn is None:
                    continue
                if cid not in self._net_drivers[dn]:
                    self._net_drivers[dn].append(cid)
                for sn in src_nets:
                    if sn is None or sn not in adj or dn not in adj:
                        continue
                    if sn == dn:
                        self._self_loop_nets.add(dn)
                    else:
                        adj[sn].add(dn)

        for cid, comp in self.cn.comps.items():
            cname = self.cn.comp_chips[cid]["name"]
            if cname == "RES":
                n1 = self.cn.get_pin_net(cid, "P1")
                n2 = self.cn.get_pin_net(cid, "P2")
                if n1 and n2 and n1 != n2:
                    self._res_edges.append((n1, n2))
                    _add_dep([n1], [n2], cid)
                    _add_dep([n2], [n1], cid)
            elif cname in ("PULLUP", "SW", "LED", "SEG7_CC", "SEG7_CA"):
                if cname in ("PULLUP", "SW"):
                    _add_dep([], [self.cn.get_pin_net(cid, "OUT")], cid)
            elif cname in ("74HC00", "74HC01", "74HC03", "74HC08", "74HC32", "74HC86"):
                _add_dep(
                    [self.cn.get_pin_net(cid, "A"), self.cn.get_pin_net(cid, "B")],
                    [self.cn.get_pin_net(cid, "Y")],
                    cid,
                )
            elif cname == "74HC04":
                _add_dep([self.cn.get_pin_net(cid, "A")], [self.cn.get_pin_net(cid, "Y")], cid)
            elif cname in ("74HC10", "74HC12"):
                _add_dep(
                    [self.cn.get_pin_net(cid, p) for p in ("A", "B", "C")],
                    [self.cn.get_pin_net(cid, "Y")],
                    cid,
                )
            elif cname == "74HC20":
                _add_dep(
                    [self.cn.get_pin_net(cid, p) for p in ("A", "B", "C", "D")],
                    [self.cn.get_pin_net(cid, "Y")],
                    cid,
                )
            elif cname == "74HC125":
                _add_dep(
                    [self.cn.get_pin_net(cid, "OE_N"), self.cn.get_pin_net(cid, "A")],
                    [self.cn.get_pin_net(cid, "Y")],
                    cid,
                )
            elif cname == "74HC126":
                _add_dep(
                    [self.cn.get_pin_net(cid, "OE"), self.cn.get_pin_net(cid, "A")],
                    [self.cn.get_pin_net(cid, "Y")],
                    cid,
                )
            elif cname == "74HC244":
                oe = self.cn.get_pin_net(cid, "OE_N")
                for i in range(4):
                    _add_dep([oe, self.cn.get_pin_net(cid, f"A{i}")], [self.cn.get_pin_net(cid, f"Y{i}")], cid)
            elif cname == "74HC245":
                ctrls = [self.cn.get_pin_net(cid, "OE_N"), self.cn.get_pin_net(cid, "DIR")]
                for i in range(8):
                    na = self.cn.get_pin_net(cid, f"A{i}")
                    nb = self.cn.get_pin_net(cid, f"B{i}")
                    _add_dep(ctrls + [na], [nb], cid)
                    _add_dep(ctrls + [nb], [na], cid)
            elif cname == "74HC138":
                srcs = [self.cn.get_pin_net(cid, p) for p in ("A", "B", "C", "G1", "G2A_N", "G2B_N")]
                dsts = [self.cn.get_pin_net(cid, f"Y{i}_N") for i in range(8)]
                _add_dep(srcs, dsts, cid)
            elif cname == "74HC151":
                srcs = [self.cn.get_pin_net(cid, p) for p in ("E_N", "S0", "S1", "S2") + tuple(f"I{i}" for i in range(8))]
                _add_dep(srcs, [self.cn.get_pin_net(cid, "Y"), self.cn.get_pin_net(cid, "Y_N")], cid)
            elif cname == "74HC153":
                srcs = [self.cn.get_pin_net(cid, p) for p in ("E_N", "S0", "S1", "I0", "I1", "I2", "I3")]
                _add_dep(srcs, [self.cn.get_pin_net(cid, "Y")], cid)
            elif cname == "74HC48":
                srcs = [self.cn.get_pin_net(cid, p) for p in ("A", "B", "C", "D", "LT_N", "BI_RBO_N", "RBI_N")]
                dsts = [self.cn.get_pin_net(cid, s) for s in _SEG_NAMES] + [self.cn.get_pin_net(cid, "BI_RBO_N")]
                _add_dep(srcs, dsts, cid)
            elif cname == "74HC74":
                _add_dep(
                    [self.cn.get_pin_net(cid, "PRE_N"), self.cn.get_pin_net(cid, "CLR_N")],
                    [self.cn.get_pin_net(cid, "Q"), self.cn.get_pin_net(cid, "Q_N")],
                    cid,
                )
            elif cname == "74HC161":
                _add_dep(
                    [self.cn.get_pin_net(cid, "ENT")],
                    [self.cn.get_pin_net(cid, f"Q{i}") for i in range(4)] + [self.cn.get_pin_net(cid, "RCO")],
                    cid,
                )
            elif cname == "74HC191":
                srcs = [self.cn.get_pin_net(cid, p) for p in ("CTEN_N", "D_U", "CLK")]
                dsts = [self.cn.get_pin_net(cid, f"Q{i}") for i in range(4)] + [
                    self.cn.get_pin_net(cid, "MAX_MIN"),
                    self.cn.get_pin_net(cid, "RCO_N"),
                ]
                _add_dep(srcs, dsts, cid)
            elif cname == "74HC194":
                _add_dep(
                    [],
                    [self.cn.get_pin_net(cid, f"Q{i}") for i in range(4)],
                    cid,
                )
            elif cname == "74HC374":
                _add_dep(
                    [self.cn.get_pin_net(cid, "OE_N")],
                    [self.cn.get_pin_net(cid, f"Q{i}") for i in range(8)],
                    cid,
                )
            elif cname == "74HC573":
                srcs = [self.cn.get_pin_net(cid, "OE_N"), self.cn.get_pin_net(cid, "LE")] + [
                    self.cn.get_pin_net(cid, f"D{i}") for i in range(8)
                ]
                dsts = [self.cn.get_pin_net(cid, f"Q{i}") for i in range(8)]
                _add_dep(srcs, dsts, cid)
            elif cname == "CD4007":
                # Bidirectional MOS switch terminals
                for g, terms in (
                    ("1G", ["1DP", "1DN"]),
                    ("2G", ["2SP", "2DP", "2SN", "2DN"]),
                    ("3G", ["3SP", "3SN", "3Y"]),
                ):
                    gn = self.cn.get_pin_net(cid, g)
                    tns = [self.cn.get_pin_net(cid, t) for t in terms]
                    _add_dep([gn] + tns, tns, cid)
            elif self.cn.comp_chips[cid].get("truth_table"):
                ch_def = self.cn.comp_chips[cid]
                unit_pins = ch_def["units"].get(self.cn.comps[cid]["unit"], {})
                srcs = [self.cn.get_pin_net(cid, pn) for pn, pi in unit_pins.items() if pi.get("dir") == "in"]
                dsts = [self.cn.get_pin_net(cid, pn) for pn, pi in unit_pins.items() if pi.get("dir") == "out"]
                _add_dep(srcs, dsts, cid)

        self._sccs = _tarjan_sccs_topo(all_nets, adj)

    def init_state(self) -> None:
        self.state = {}
        self.prev_clk = {}
        for cid in self.cn.comps:
            cname = self.cn.comp_chips[cid]["name"]
            if cname == "74HC74":
                self.state[cid] = {"q": 0}
                self.prev_clk[cid] = 0
            elif cname in ("74HC161", "74HC191", "74HC194"):
                self.state[cid] = {"bits": [0, 0, 0, 0]}
                self.prev_clk[cid] = 0
            elif cname in ("74HC374", "74HC573"):
                self.state[cid] = {"bits": [0] * 8}
                self.prev_clk[cid] = 0
        self.net_val = {nm: "Z" for nm in self.cn.net_nodes}
        self.net_val["VCC"] = 1
        self.net_val["GND"] = 0
        self.converged = True
        self.unconverged_nets = []
        self.ever_unconverged = False
        self.all_unconverged_nets = set()
        self.ripple_error = None
        self.track_events = False
        self.events: dict[str, dict[str, Any]] = {}
        self._prev_async_active: dict[tuple[str, str], bool] = {}
        self._has_observables = any(
            c["name"] in ("SEG7_CC", "SEG7_CA", "LED", "74HC48")
            for c in self.cn.comp_chips.values()
        )
        self._last_high_obs: dict[str, Any] | None = None
        self._clk_fanin_regs_cache: dict[str, set[str]] = {}
        self._reset_event_counters()

    def _reset_event_counters(self) -> None:
        self.events = {}
        self._prev_async_active = {}
        self._edge_before = {}
        for cid in self.state:
            self.events[cid] = {
                "chip": self.cn.comp_chips[cid]["name"],
                "clock_edges": 0,
                "enabled_edges": 0,
                "state_changes": 0,
                "async_assertions": {},
                "async_active_phases": {},
                "load_events": 0,
                "async_load_state_changes": 0,
                "async_clear_state_changes": 0,
                "async_preset_state_changes": 0,
                "same_phase_reload": 0,
                "visible_changes": 0,
                "blocked_by": {},
                "control_histogram": {},
                "actions": {"count": 0, "load": 0, "hold": 0, "clear": 0, "preset": 0, "shift": 0, "unknown": 0},
                "derived_clk_triggers": {},
            }

    def _record_edge_controls(self, cid: str, snap: dict[str, Any], pin_names: tuple[str, ...]) -> None:
        if not self.track_events or cid not in self.events:
            return
        hist = self.events[cid]["control_histogram"]
        for pname in pin_names:
            val = snap.get(pname)
            slot = hist.setdefault(pname, {"low": 0, "high": 0, "unknown": 0})
            if val == 0:
                slot["low"] += 1
            elif val == 1:
                slot["high"] += 1
            else:
                slot["unknown"] += 1

    def _inc_action(self, cid: str, action: str) -> None:
        if not self.track_events or cid not in self.events:
            return
        acts = self.events[cid]["actions"]
        if action in acts:
            acts[action] += 1

    def _inc_event_map(self, cid: str, field: str, key: str) -> None:
        if not self.track_events or cid not in self.events:
            return
        mp = self.events[cid][field]
        mp[key] = mp.get(key, 0) + 1

    def _sample_async_phase_events(self, *, phase=True) -> None:
        """Sample asynchronous control pin levels once per settled phase (never per settle() iteration!)."""
        if not self.track_events:
            return
        if phase:
            for cid, before in self._edge_before.items():
                self.events[cid]["visible_changes"] += int(before != self.state[cid])
            self._edge_before.clear()
        for cid in self.state:
            cname = self.cn.comp_chips[cid]["name"]
            checks: list[tuple[str, bool, bool]] = []  # (label, is_active, is_load)
            if cname in ("74HC191", "74HC161"):
                pins = ("D_U", "CTEN_N", "LOAD_N") if cname == "74HC191" else ("ENP", "ENT", "LD_N", "CLR_N")
                self.events[cid]["controls"] = {pin: self._pin_v(cid, pin) for pin in pins}
            if cname == "74HC74":
                pre_low = self._pin_v(cid, "PRE_N") == 0
                clr_low = self._pin_v(cid, "CLR_N") == 0
                if pre_low and clr_low:
                    checks.append(("PRE_N+CLR_N=0", True, False))
                else:
                    checks.append(("PRE_N=0", pre_low, False))
                    checks.append(("CLR_N=0", clr_low, False))
            elif cname in ("74HC161", "74HC194"):
                checks.append(("CLR_N=0", self._pin_v(cid, "CLR_N") == 0, False))
            elif cname == "74HC191":
                checks.append(("LOAD_N=0", self._pin_v(cid, "LOAD_N") == 0, True))
            for label, active, is_load in checks:
                key = (cid, label)
                was_active = self._prev_async_active.get(key, False)
                if active:
                    if phase:
                        self._inc_event_map(cid, "async_active_phases", label)
                    if not was_active:
                        self._inc_event_map(cid, "async_assertions", label)
                        if is_load and cid in self.events:
                            self.events[cid]["load_events"] += 1
                self._prev_async_active[key] = active

    def get_state_bits_map(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for cid in sorted(self.state.keys()):
            cname = self.cn.comp_chips[cid]["name"]
            if cname == "74HC74":
                out[cid] = str(self.state[cid]["q"])
            else:
                out[cid] = _bits_to_str(self.state[cid]["bits"])
        return out

    def get_state_tuple(self) -> tuple[int, ...]:
        res: list[int] = []
        for cid in sorted(self.state.keys()):
            cname = self.cn.comp_chips[cid]["name"]
            if cname == "74HC74":
                v = self.state[cid]["q"]
                res.append(int(v) if v in (0, 1) else 0)
            else:
                iv = _bits_to_int(self.state[cid]["bits"])
                res.append(iv if iv is not None else 0)
        return tuple(res)

    def set_state_tuple(self, tup: tuple[int, ...]) -> None:
        for cid, v in zip(sorted(self.state.keys()), tup):
            cname = self.cn.comp_chips[cid]["name"]
            if cname == "74HC74":
                self.state[cid]["q"] = v & 1
            elif cname in ("74HC161", "74HC191", "74HC194"):
                self.state[cid]["bits"] = _int_to_bits(v & 0xF, 4)
            else:
                self.state[cid]["bits"] = _int_to_bits(v & 0xFF, 8)

    def _pin_v(self, cid: str, pname: str) -> int | str:
        net = self.cn.get_pin_net(cid, pname)
        if net is None:
            return "Z"
        return self.net_val.get(net, "Z")

    def _eval_drivers_for_nets(
        self,
        target_nets: set[str],
        input_vals: dict[str, int],
    ) -> dict[str, int | str]:
        """Compute next resolved values for target_nets using exact external drivers,
        bidirectional CD4007 switch-network union-find, and non-oscillating RES propagation.
        """
        strong: dict[str, list[int | str]] = defaultdict(list)
        weak: dict[str, list[int | str]] = defaultdict(list)

        # Collect relevant components driving any net in target_nets (plus switch/RES peers)
        relevant_cids: set[str] = set()
        for nm in target_nets:
            if nm == "VCC":
                strong[nm].append(1)
            elif nm == "GND":
                strong[nm].append(0)
            for nd in self.cn.net_nodes.get(nm, []):
                if nd in self.cn.inputs:
                    val = _to_logic(input_vals.get(nd, self.cn.inputs[nd]["default"]))
                    strong[nm].append(val)
            for cid in self._net_drivers.get(nm, []):
                relevant_cids.add(cid)

        # Helper to record a driver into buckets
        def _drv(bucket: dict[str, list[int | str]], cid: str, pname: str, val: int | str) -> None:
            if val == "Z":
                return
            net = self.cn.get_pin_net(cid, pname)
            if net is not None:
                bucket[net].append(val)

        # Track CD4007 bidirectional conducting edges & internal rail attachments
        mos_edges: list[tuple[str, str]] = []
        mos_rail_drives: list[tuple[str, int]] = []  # (net, rail_val)
        mos_nets_touched: set[str] = set()

        # Also evaluate ALL CD4007 and RES components in the netlist when a target net touches them
        # (ensures bidirectional switch components see drivers from sibling nets outside target_nets!)
        if any(self.cn.comp_chips[cid]["name"] in ("CD4007", "RES") for cid in relevant_cids):
            # Include all external drivers on any net connected via CD4007 or RES to target_nets
            sw_queue = deque(target_nets)
            sw_nets = set(target_nets)
            sw_adj: dict[str, set[str]] = defaultdict(set)
            for cid, comp in self.cn.comps.items():
                cn_name = self.cn.comp_chips[cid]["name"]
                if cn_name == "RES":
                    n1, n2 = self.cn.get_pin_net(cid, "P1"), self.cn.get_pin_net(cid, "P2")
                    if n1 and n2:
                        sw_adj[n1].add(n2)
                        sw_adj[n2].add(n1)
                elif cn_name == "CD4007":
                    for terms in (["1DP", "1DN"], ["2SP", "2DP"], ["2SN", "2DN"], ["3SP", "3Y"], ["3SN", "3Y"]):
                        na = self.cn.get_pin_net(cid, terms[0])
                        nb = self.cn.get_pin_net(cid, terms[1])
                        if na and nb:
                            sw_adj[na].add(nb)
                            sw_adj[nb].add(na)
            while sw_queue:
                cur = sw_queue.popleft()
                for nxt in sw_adj.get(cur, ()):
                    if nxt not in sw_nets:
                        sw_nets.add(nxt)
                        sw_queue.append(nxt)
                        if nxt == "VCC":
                            strong[nxt].append(1)
                        elif nxt == "GND":
                            strong[nxt].append(0)
                        for nd in self.cn.net_nodes.get(nxt, []):
                            if nd in self.cn.inputs:
                                val = _to_logic(input_vals.get(nd, self.cn.inputs[nd]["default"]))
                                strong[nxt].append(val)
                        for cid in self._net_drivers.get(nxt, []):
                            relevant_cids.add(cid)

        # Evaluate active drivers
        for cid in relevant_cids:
            cname = self.cn.comp_chips[cid]["name"]

            if cname == "PULLUP":
                _drv(weak, cid, "OUT", 1)
            elif cname == "SW":
                bv = _sw_binding_value(self.cn, cid)
                if bv is not None:
                    _drv(strong, cid, "OUT", bv)
                elif cid in self.cn.inputs:
                    val = _to_logic(input_vals.get(cid, self.cn.inputs[cid]["default"]))
                    _drv(strong, cid, "OUT", val)
            elif cname == "RES":
                continue  # Handled in non-oscillating passive pass below
            elif cname == "74HC00":
                _drv(strong, cid, "Y", _l_not(_l_and(self._pin_v(cid, "A"), self._pin_v(cid, "B"))))
            elif cname in ("74HC01", "74HC03"):
                y = _l_not(_l_and(self._pin_v(cid, "A"), self._pin_v(cid, "B")))
                _drv(strong, cid, "Y", 0 if y == 0 else ("Z" if y == 1 else "X"))
            elif cname == "74HC04":
                _drv(strong, cid, "Y", _l_not(self._pin_v(cid, "A")))
            elif cname == "74HC08":
                _drv(strong, cid, "Y", _l_and(self._pin_v(cid, "A"), self._pin_v(cid, "B")))
            elif cname == "74HC10":
                _drv(strong, cid, "Y", _l_not(_l_and(self._pin_v(cid, "A"), self._pin_v(cid, "B"), self._pin_v(cid, "C"))))
            elif cname == "74HC12":
                y = _l_not(_l_and(self._pin_v(cid, "A"), self._pin_v(cid, "B"), self._pin_v(cid, "C")))
                _drv(strong, cid, "Y", 0 if y == 0 else ("Z" if y == 1 else "X"))
            elif cname == "74HC20":
                _drv(
                    strong,
                    cid,
                    "Y",
                    _l_not(_l_and(self._pin_v(cid, "A"), self._pin_v(cid, "B"), self._pin_v(cid, "C"), self._pin_v(cid, "D"))),
                )
            elif cname == "74HC32":
                _drv(strong, cid, "Y", _l_or(self._pin_v(cid, "A"), self._pin_v(cid, "B")))
            elif cname == "74HC86":
                _drv(strong, cid, "Y", _l_xor(self._pin_v(cid, "A"), self._pin_v(cid, "B")))
            elif cname == "74HC125":
                oe_n = self._pin_v(cid, "OE_N")
                if oe_n == 0:
                    _drv(strong, cid, "Y", self._pin_v(cid, "A"))
                elif oe_n == "X":
                    _drv(strong, cid, "Y", "X")
            elif cname == "74HC126":
                oe = self._pin_v(cid, "OE")
                if oe == 1:
                    _drv(strong, cid, "Y", self._pin_v(cid, "A"))
                elif oe == "X":
                    _drv(strong, cid, "Y", "X")
            elif cname == "74HC244":
                oe_n = self._pin_v(cid, "OE_N")
                if oe_n == 0:
                    for i in range(4):
                        _drv(strong, cid, f"Y{i}", self._pin_v(cid, f"A{i}"))
                elif oe_n == "X":
                    for i in range(4):
                        _drv(strong, cid, f"Y{i}", "X")
            elif cname == "74HC245":
                oe_n = self._pin_v(cid, "OE_N")
                direction = self._pin_v(cid, "DIR")
                if oe_n == 0:
                    if direction == 1:
                        for i in range(8):
                            _drv(strong, cid, f"B{i}", self._pin_v(cid, f"A{i}"))
                    elif direction == 0:
                        for i in range(8):
                            _drv(strong, cid, f"A{i}", self._pin_v(cid, f"B{i}"))
                    elif direction == "X":
                        for i in range(8):
                            _drv(strong, cid, f"A{i}", "X")
                            _drv(strong, cid, f"B{i}", "X")
                elif oe_n == "X":
                    for i in range(8):
                        _drv(strong, cid, f"A{i}", "X")
                        _drv(strong, cid, f"B{i}", "X")
            elif cname == "74HC138":
                g1 = self._pin_v(cid, "G1")
                g2a = self._pin_v(cid, "G2A_N")
                g2b = self._pin_v(cid, "G2B_N")
                if g1 == 0 or g2a == 1 or g2b == 1:
                    for i in range(8):
                        _drv(strong, cid, f"Y{i}_N", 1)
                elif g1 == 1 and g2a == 0 and g2b == 0:
                    a, b, c = self._pin_v(cid, "A"), self._pin_v(cid, "B"), self._pin_v(cid, "C")
                    if a in (0, 1) and b in (0, 1) and c in (0, 1):
                        sel = (int(c) << 2) | (int(b) << 1) | int(a)
                        for i in range(8):
                            _drv(strong, cid, f"Y{i}_N", 0 if i == sel else 1)
                    else:
                        for i in range(8):
                            _drv(strong, cid, f"Y{i}_N", "X")
                else:
                    for i in range(8):
                        _drv(strong, cid, f"Y{i}_N", "X")
            elif cname == "74HC151":
                en_n = self._pin_v(cid, "E_N")
                if en_n == 1:
                    _drv(strong, cid, "Y", 0)
                    _drv(strong, cid, "Y_N", 1)
                elif en_n == 0:
                    s0, s1, s2 = self._pin_v(cid, "S0"), self._pin_v(cid, "S1"), self._pin_v(cid, "S2")
                    if s0 in (0, 1) and s1 in (0, 1) and s2 in (0, 1):
                        sel = (int(s2) << 2) | (int(s1) << 1) | int(s0)
                        y = self._pin_v(cid, f"I{sel}")
                        y = "X" if y == "Z" else y
                        _drv(strong, cid, "Y", y)
                        _drv(strong, cid, "Y_N", _l_not(y))
                    else:
                        _drv(strong, cid, "Y", "X")
                        _drv(strong, cid, "Y_N", "X")
                else:
                    _drv(strong, cid, "Y", "X")
                    _drv(strong, cid, "Y_N", "X")
            elif cname == "74HC153":
                en_n = self._pin_v(cid, "E_N")
                if en_n == 1:
                    _drv(strong, cid, "Y", 0)
                elif en_n == 0:
                    s0, s1 = self._pin_v(cid, "S0"), self._pin_v(cid, "S1")
                    if s0 in (0, 1) and s1 in (0, 1):
                        sel = (int(s1) << 1) | int(s0)
                        y = self._pin_v(cid, f"I{sel}")
                        _drv(strong, cid, "Y", "X" if y == "Z" else y)
                    else:
                        _drv(strong, cid, "Y", "X")
                else:
                    _drv(strong, cid, "Y", "X")
            elif cname == "74HC48":
                lt_n = self._pin_v(cid, "LT_N")
                bi_net = self.cn.get_pin_net(cid, "BI_RBO_N")
                # Determine external BI_RBO_N state (excluding this chip's own RBO pull-down)
                ext_bi = self._pin_v(cid, "BI_RBO_N")
                rbi_n = self._pin_v(cid, "RBI_N")
                abcd = [self._pin_v(cid, p) for p in ("A", "B", "C", "D")]
                bcd = _bits_to_int(abcd)
                rbo_low = lt_n == 1 and rbi_n == 0 and bcd == 0
                if rbo_low and bi_net is not None:
                    # Open-collector sink on BI_RBO_N (drives LOW only, wired-AND safe)
                    strong[bi_net].append(0)
                # External blanking overrides everything except if only this chip itself pulled RBO low
                if ext_bi == 0 and not rbo_low:
                    segs: tuple[int | str, ...] = (0, 0, 0, 0, 0, 0, 0)
                elif rbo_low:
                    segs = (0, 0, 0, 0, 0, 0, 0)
                elif lt_n == 0:
                    segs = (1, 1, 1, 1, 1, 1, 1)
                elif bcd is not None:
                    segs = _SEG48_TABLE[bcd]
                else:
                    segs = ("X",) * 7
                for sname, sval in zip(_SEG_NAMES, segs):
                    _drv(strong, cid, sname, sval)
            elif cname == "74HC74":
                pre_n = self._pin_v(cid, "PRE_N")
                clr_n = self._pin_v(cid, "CLR_N")
                if pre_n == 0 and clr_n == 0:
                    _drv(strong, cid, "Q", 1)
                    _drv(strong, cid, "Q_N", 1)
                else:
                    q = self.state[cid]["q"]
                    _drv(strong, cid, "Q", q)
                    _drv(strong, cid, "Q_N", _l_not(q))
            elif cname == "74HC161":
                bits = self.state[cid]["bits"]
                for i in range(4):
                    _drv(strong, cid, f"Q{i}", bits[i])
                ent = self._pin_v(cid, "ENT")
                iv = _bits_to_int(bits)
                if ent == 0:
                    rco: int | str = 0
                elif iv is not None and ent == 1:
                    rco = 1 if iv == 15 else 0
                else:
                    rco = "X"
                _drv(strong, cid, "RCO", rco)
            elif cname == "74HC191":
                bits = self.state[cid]["bits"]
                for i in range(4):
                    _drv(strong, cid, f"Q{i}", bits[i])
                d_u = self._pin_v(cid, "D_U")
                cten_n = self._pin_v(cid, "CTEN_N")
                clk = self._pin_v(cid, "CLK")
                iv = _bits_to_int(bits)
                if iv is not None and d_u in (0, 1):
                    mm: int | str = 1 if ((d_u == 0 and iv == 15) or (d_u == 1 and iv == 0)) else 0
                else:
                    mm = "X"
                _drv(strong, cid, "MAX_MIN", mm)
                if mm == 1 and cten_n == 0 and clk == 0:
                    rco_n: int | str = 0
                elif mm == 0 or cten_n == 1 or clk == 1:
                    rco_n = 1
                else:
                    rco_n = "X"
                _drv(strong, cid, "RCO_N", rco_n)
            elif cname == "74HC194":
                bits = self.state[cid]["bits"]
                for i in range(4):
                    _drv(strong, cid, f"Q{i}", bits[i])
            elif cname == "74HC374":
                oe_n = self._pin_v(cid, "OE_N")
                if oe_n == 0:
                    bits = self.state[cid]["bits"]
                    for i in range(8):
                        _drv(strong, cid, f"Q{i}", bits[i])
                elif oe_n == "X":
                    for i in range(8):
                        _drv(strong, cid, f"Q{i}", "X")
            elif cname == "74HC573":
                le = self._pin_v(cid, "LE")
                oe_n = self._pin_v(cid, "OE_N")
                if le == 1:
                    new_bits = []
                    for i in range(8):
                        dv = self._pin_v(cid, f"D{i}")
                        new_bits.append(dv if dv in (0, 1) else "X")
                    self.state[cid]["bits"] = new_bits
                elif le == "X":
                    self.state[cid]["bits"] = ["X"] * 8
                if oe_n == 0:
                    bits = self.state[cid]["bits"]
                    for i in range(8):
                        _drv(strong, cid, f"Q{i}", bits[i])
                elif oe_n == "X":
                    for i in range(8):
                        _drv(strong, cid, f"Q{i}", "X")
            elif cname == "CD4007":
                # Bidirectional MOS switch-network edges
                if self.cn.get_pin_net(cid, "1G") is not None:
                    g1 = self._pin_v(cid, "1G")
                    if g1 == 0:
                        np = self.cn.get_pin_net(cid, "1DP")
                        if np:
                            mos_rail_drives.append((np, 1))
                            mos_nets_touched.add(np)
                    elif g1 == 1:
                        nn = self.cn.get_pin_net(cid, "1DN")
                        if nn:
                            mos_rail_drives.append((nn, 0))
                            mos_nets_touched.add(nn)
                if self.cn.get_pin_net(cid, "2G") is not None:
                    g2 = self._pin_v(cid, "2G")
                    if g2 == 0:
                        ns, nd = self.cn.get_pin_net(cid, "2SP"), self.cn.get_pin_net(cid, "2DP")
                        if ns and nd:
                            mos_edges.append((ns, nd))
                            mos_nets_touched.update((ns, nd))
                    elif g2 == 1:
                        ns, nd = self.cn.get_pin_net(cid, "2SN"), self.cn.get_pin_net(cid, "2DN")
                        if ns and nd:
                            mos_edges.append((ns, nd))
                            mos_nets_touched.update((ns, nd))
                if self.cn.get_pin_net(cid, "3G") is not None:
                    g3 = self._pin_v(cid, "3G")
                    if g3 == 0:
                        ns, ny = self.cn.get_pin_net(cid, "3SP"), self.cn.get_pin_net(cid, "3Y")
                        if ns and ny:
                            mos_edges.append((ns, ny))
                            mos_nets_touched.update((ns, ny))
                    elif g3 == 1:
                        ns, ny = self.cn.get_pin_net(cid, "3SN"), self.cn.get_pin_net(cid, "3Y")
                        if ns and ny:
                            mos_edges.append((ns, ny))
                            mos_nets_touched.update((ns, ny))
            elif self.cn.comp_chips[cid].get("truth_table"):
                # Declarative combinational truth-table evaluation for user-defined custom chips
                ch_def = self.cn.comp_chips[cid]
                comp_def = self.cn.comps[cid]
                tt_rows = ch_def["truth_table"]
                matched_row = None
                for row in tt_rows:
                    r_in = row.get("in") or {}
                    if all(self._pin_v(cid, k) == v for k, v in r_in.items()):
                        matched_row = row
                        break
                if matched_row is not None:
                    for ok_pin, ov in (matched_row.get("out") or {}).items():
                        _drv(strong, cid, ok_pin, ov)
                else:
                    upins = ch_def["units"].get(comp_def["unit"], {})
                    for pname, pinfo in upins.items():
                        if pinfo.get("dir") == "out":
                            _drv(strong, cid, pname, "X")

        # Apply CD4007 internal rail drives & solve conducting MOS switch components bidirectionally
        for net, rval in mos_rail_drives:
            strong[net].append(rval)

        if mos_edges:
            mp: dict[str, str] = {nm: nm for nm in mos_nets_touched}

            def mfind(x: str) -> str:
                while mp[x] != x:
                    mp[x] = mp[mp[x]]
                    x = mp[x]
                return x

            for a, b in mos_edges:
                ra, rb = mfind(a), mfind(b)
                if ra != rb:
                    mp[rb] = ra

            groups: dict[str, list[str]] = defaultdict(list)
            for nm in mos_nets_touched:
                groups[mfind(nm)].append(nm)

            for grp_nets in groups.values():
                if len(grp_nets) <= 1:
                    continue
                g_strong: list[int | str] = []
                g_weak: list[int | str] = []
                for nm in grp_nets:
                    g_strong.extend(strong.get(nm, []))
                    g_weak.extend(weak.get(nm, []))
                g_val = _resolve_drivers(g_strong, g_weak)
                if g_val != "Z":
                    for nm in grp_nets:
                        strong[nm] = [g_val]

        # Non-oscillating series RES propagation: BFS from external drivers over RES graph
        if self._res_edges:
            res_adj: dict[str, set[str]] = defaultdict(set)
            for a, b in self._res_edges:
                res_adj[a].add(b)
                res_adj[b].add(a)
            # Determine initial active (non-RES) strong/weak drivers on all nets touching RES
            ext_resolved: dict[str, int | str] = {}
            for nm in res_adj:
                rv = _resolve_drivers(strong.get(nm, []), weak.get(nm, []))
                if rv != "Z":
                    ext_resolved[nm] = rv
            visited_r: set[str] = set()
            for nm in res_adj:
                if nm in visited_r:
                    continue
                comp_nets: list[str] = []
                dq = deque([nm])
                visited_r.add(nm)
                while dq:
                    cur = dq.popleft()
                    comp_nets.append(cur)
                    for nxt in res_adj.get(cur, ()):
                        if nxt not in visited_r:
                            visited_r.add(nxt)
                            dq.append(nxt)
                # Gather external drivers (NOT resistor-echoed drives!) across the resistor network
                r_vals: list[int | str] = []
                for cn_nm in comp_nets:
                    if cn_nm in ext_resolved:
                        r_vals.append(ext_resolved[cn_nm])
                if r_vals:
                    for cn_nm in comp_nets:
                        if cn_nm not in ext_resolved:
                            weak[cn_nm].extend(r_vals)

        return {
            nm: _resolve_drivers(strong.get(nm, []), weak.get(nm, []))
            for nm in target_nets
        }

    def _probe_scc_fixed_point(
        self,
        scc_set: set[str],
        input_vals: dict[str, int | str],
        max_scc_iters: int,
    ) -> bool:
        """Exact single-break-node fixed-point test distinguishing bistable SCCs from oscillators.

        Returns True if a genuine binary fixed point exists (bistable/monostable),
        False if NEITHER seed (0 nor 1) admits a self-consistent fixed point (oscillator).
        Always restores saved net values before returning.
        """
        saved = {nm: self.net_val[nm] for nm in scc_set}
        # Prefer a net actively driven by a non-RES logic gate as the break node
        candidates = sorted(
            scc_set,
            key=lambda nm: (
                0
                if any(self.cn.comp_chips[cid]["name"] != "RES" for cid in self._net_drivers.get(nm, []))
                else 1,
                nm,
            ),
        )
        if not candidates:
            return True
        break_net = candidates[0]
        rest_nets = scc_set - {break_net}

        try:
            for seed in (0, 1):
                # Initialize SCC with break_net pinned to seed
                for nm in scc_set:
                    self.net_val[nm] = "X"
                self.net_val[break_net] = seed
                # Propagate through the open-loop remainder (keep break_net pinned)
                rest_settled = True
                if rest_nets:
                    rest_settled = False
                    for _ in range(max_scc_iters):
                        nv = self._eval_drivers_for_nets(rest_nets, input_vals)
                        changed = False
                        for nm, val in nv.items():
                            if val != self.net_val.get(nm):
                                self.net_val[nm] = val
                                changed = True
                        if not changed:
                            rest_settled = True
                            break
                if not rest_settled:
                    # Wait: if the open-loop remainder STILL doesn't settle with break_net pinned,
                    # check if break_net simply closes an outer loop or remainder itself oscillates.
                    continue
                # Evaluate open-loop return value at break_net
                ret_val = self._eval_drivers_for_nets({break_net}, input_vals)[break_net]
                if ret_val == seed:
                    return True
            return False
        finally:
            self.net_val.update(saved)

    def _async_updates(self):
        for cid, state in self.state.items():
            chip = self.cn.comp_chips[cid]["name"]
            if chip == "74HC74":
                pre, clr = self._pin_v(cid, "PRE_N"), self._pin_v(cid, "CLR_N")
                if pre == clr == 0 or pre == clr == 1:
                    continue
                value = 1 if pre == 0 else 0 if clr == 0 else "X"
                if value != state["q"]:
                    yield cid, "q", value, "preset" if pre == 0 else "clear"
            elif chip in ("74HC191", "74HC161", "74HC194"):
                load = chip == "74HC191"
                control = self._pin_v(cid, "LOAD_N" if load else "CLR_N")
                if control not in (0, "X"):
                    continue
                bits = [0]*4
                if control == "X":
                    bits = ["X"]*4
                elif load:
                    data = (self._pin_v(cid, f"D{idx}") for idx in range(4))
                    bits = [bit if bit in (0, 1) else "X" for bit in data]
                if bits != state["bits"]:
                    yield cid, "bits", bits, "load" if load else "clear"

    def settle(self, input_vals: dict[str, int | str], max_scc_iters: int = 64) -> bool:
        transient_candidates: list[tuple[str, str, str]] = []
        for _ in range(max_scc_iters):
            if not self._settle_comb(input_vals, max_scc_iters):
                return False
            self._sample_async_phase_events(phase=False)
            updates = list(self._async_updates())
            if not updates:
                if self.track_events and transient_candidates:
                    for cid, ctrl_pin, ctrl_net in transient_candidates:
                        # Confirm the async control net genuinely self-recovered to inactive high (1) in the same settle
                        if self.net_val.get(ctrl_net) == 1:
                            self.events[cid].setdefault("self_clearing_pulse_nets", set()).add((ctrl_net, ctrl_pin))
                return True
            for cid, key, value, action in updates:
                self.state[cid][key] = value
                if self.track_events:
                    event = self.events[cid]
                    event["state_changes"] += 1
                    event[f"async_{action}_state_changes"] += 1
                    if cid in self._edge_before:
                        event["same_phase_reload"] += 1
                        event["reload_controls"] = event.get("controls", {})
                        chip_n = self.cn.comp_chips[cid]["name"]
                        ctrl_pin = (
                            "LOAD_N" if chip_n == "74HC191"
                            else ("PRE_N" if action == "preset" else "CLR_N")
                        )
                        ctrl_net = self.cn.get_pin_net(cid, ctrl_pin)
                        if ctrl_net and ctrl_net not in ("VCC", "GND"):
                            transient_candidates.append((cid, ctrl_pin, ctrl_net))
        self.converged = False
        self.ever_unconverged = True
        self.unconverged_nets = sorted({self.cn.get_pin_net(cid, "Q" if key == "q" else "Q0")
                                        for cid, key, *_ in updates} - {None})
        self.all_unconverged_nets.update(self.unconverged_nets)
        return False

    def _settle_comb(self, input_vals: dict[str, int | str], max_scc_iters: int = 64) -> bool:
        """Evaluate acyclic SCCs in topological order (1 pass!) and classify feedback SCCs accurately."""
        self.converged = True
        self.unconverged_nets = []

        for scc in self._sccs:
            scc_set = set(scc)
            has_passive = any(
                self.cn.comp_chips[cid]["name"] in ("RES", "CD4007")
                for nm in scc
                for cid in self._net_drivers.get(nm, [])
            )
            has_active_gate_loop = len(scc) > 1 or any(nm in self._self_loop_nets for nm in scc)
            is_cyclic = has_active_gate_loop or has_passive

            if not is_cyclic:
                # Single-pass topological evaluation (handles 41-stage inverter chain instantly!)
                nv = self._eval_drivers_for_nets(scc_set, input_vals)
                for nm, val in nv.items():
                    self.net_val[nm] = val
            else:
                converged_here = False
                for _ in range(max_scc_iters):
                    nv = self._eval_drivers_for_nets(scc_set, input_vals)
                    changed = False
                    for nm, val in nv.items():
                        if val != self.net_val.get(nm):
                            self.net_val[nm] = val
                            changed = True
                    if not changed:
                        converged_here = True
                        break

                has_seq_driver = any(
                    self.cn.comp_chips[cid]["name"] in SEQ_CHIPS
                    for nm in scc_set
                    for cid in self._net_drivers.get(nm, [])
                )
                has_non_res_driver = any(
                    self.cn.comp_chips[cid]["name"] not in ("RES", "CD4007")
                    for nm in scc_set
                    for cid in self._net_drivers.get(nm, [])
                )
                # Classify cyclic pure-combinational feedback (including RES loops!)
                if has_active_gate_loop and has_non_res_driver and not has_seq_driver:
                    if not converged_here:
                        # Failed fixed-point iteration -> confirm bistable vs oscillator via break-node probe
                        if self._probe_scc_fixed_point(scc_set, input_vals, max_scc_iters):
                            converged_here = True
                    elif all(self.net_val.get(nm) == "X" for nm in scc_set):
                        # Converged only to all-'X' -> check if a genuine binary fixed point exists
                        if not self._probe_scc_fixed_point(scc_set, input_vals, max_scc_iters):
                            converged_here = False

                if not converged_here:
                    self.converged = False
                    self.ever_unconverged = True
                    self.unconverged_nets.extend(sorted(scc_set))
                    self.all_unconverged_nets.update(scc_set)

        return self.converged

    def _capture_clk_levels(self) -> None:
        for cid in self.state:
            if self.cn.comp_chips[cid]["name"] == "74HC573":
                continue
            self.prev_clk[cid] = self._pin_v(cid, "CLK")

    def _snapshot_seq_inputs(self) -> dict[str, dict[str, Any]]:
        """Capture pre-edge setup values for all clocked sequential elements."""
        snaps: dict[str, dict[str, Any]] = {}
        for cid in self.state:
            cname = self.cn.comp_chips[cid]["name"]
            if cname == "74HC74":
                snaps[cid] = {
                    "PRE_N": self._pin_v(cid, "PRE_N"),
                    "CLR_N": self._pin_v(cid, "CLR_N"),
                    "D": self._pin_v(cid, "D"),
                }
            elif cname == "74HC161":
                snaps[cid] = {
                    "CLR_N": self._pin_v(cid, "CLR_N"),
                    "LD_N": self._pin_v(cid, "LD_N"),
                    "ENP": self._pin_v(cid, "ENP"),
                    "ENT": self._pin_v(cid, "ENT"),
                    "D": [self._pin_v(cid, f"D{i}") for i in range(4)],
                }
            elif cname == "74HC191":
                snaps[cid] = {
                    "LOAD_N": self._pin_v(cid, "LOAD_N"),
                    "CTEN_N": self._pin_v(cid, "CTEN_N"),
                    "D_U": self._pin_v(cid, "D_U"),
                }
            elif cname == "74HC194":
                snaps[cid] = {
                    "CLR_N": self._pin_v(cid, "CLR_N"),
                    "S0": self._pin_v(cid, "S0"),
                    "S1": self._pin_v(cid, "S1"),
                    "DSR": self._pin_v(cid, "DSR"),
                    "DSL": self._pin_v(cid, "DSL"),
                    "D": [self._pin_v(cid, f"D{i}") for i in range(4)],
                }
            elif cname == "74HC374":
                snaps[cid] = {
                    "D": [self._pin_v(cid, f"D{i}") for i in range(8)],
                }
        return snaps

    def _apply_posedge_updates(self, pending: list[tuple[str, str, dict[str, Any]]]) -> None:
        for cid, cname, snap in pending:
            ev = self.events.get(cid) if self.track_events else None
            if ev is not None:
                ev["clock_edges"] += 1
                self._edge_before.setdefault(cid, dict(self.state[cid]))
            if cname == "74HC74":
                self._record_edge_controls(cid, snap, ("PRE_N", "CLR_N"))
                act74, _ = _classify_edge_action(cname, snap)
                self._inc_action(cid, act74)
                if act74 == "load":
                    if ev is not None:
                        ev["enabled_edges"] += 1
                    nq = snap["D"] if snap["D"] in (0, 1) else "X"
                    if ev is not None and nq != self.state[cid]["q"]:
                        ev["state_changes"] += 1
                    self.state[cid]["q"] = nq
                else:
                    if snap["PRE_N"] != 1:
                        self._inc_event_map(cid, "blocked_by", f"PRE_N={snap['PRE_N']}")
                    if snap["CLR_N"] != 1:
                        self._inc_event_map(cid, "blocked_by", f"CLR_N={snap['CLR_N']}")
            elif cname == "74HC161":
                self._record_edge_controls(cid, snap, ("CLR_N", "LD_N", "ENP", "ENT"))
                act161, _ = _classify_edge_action(cname, snap)
                self._inc_action(cid, act161)
                if snap["CLR_N"] == 1:
                    ld_n = snap["LD_N"]
                    old_b = list(self.state[cid]["bits"])
                    if ld_n == 0:
                        if ev is not None:
                            ev["enabled_edges"] += 1
                            ev["load_events"] += 1
                        # LD_N == 0 has priority! Unknown data bits load 'X', NEVER fall through to counting!
                        self.state[cid]["bits"] = [b if b in (0, 1) else "X" for b in snap["D"]]
                    elif ld_n == 1:
                        enp, ent = snap["ENP"], snap["ENT"]
                        if enp == 1 and ent == 1:
                            if ev is not None:
                                ev["enabled_edges"] += 1
                            iv = _bits_to_int(self.state[cid]["bits"])
                            if iv is not None:
                                self.state[cid]["bits"] = _int_to_bits((iv + 1) & 0xF, 4)
                            else:
                                self.state[cid]["bits"] = ["X"] * 4
                        elif enp == "X" or ent == "X":
                            self._inc_event_map(cid, "blocked_by", f"ENP={enp},ENT={ent}")
                            self.state[cid]["bits"] = ["X"] * 4
                        else:
                            if enp != 1:
                                self._inc_event_map(cid, "blocked_by", f"ENP={enp}")
                            if ent != 1:
                                self._inc_event_map(cid, "blocked_by", f"ENT={ent}")
                    else:
                        self._inc_event_map(cid, "blocked_by", f"LD_N={ld_n}")
                        self.state[cid]["bits"] = ["X"] * 4
                    if ev is not None and self.state[cid]["bits"] != old_b:
                        ev["state_changes"] += 1
                else:
                    self._inc_event_map(cid, "blocked_by", f"CLR_N={snap['CLR_N']}")
            elif cname == "74HC191":
                self._record_edge_controls(cid, snap, ("LOAD_N", "CTEN_N", "D_U"))
                act191, _ = _classify_edge_action(cname, snap)
                self._inc_action(cid, act191)
                if snap["LOAD_N"] == 0:
                    self._inc_event_map(cid, "blocked_by", "LOAD_N=0")
                elif snap["LOAD_N"] == 1 and snap["CTEN_N"] == 0:
                    if ev is not None:
                        ev["enabled_edges"] += 1
                    old_b = list(self.state[cid]["bits"])
                    iv = _bits_to_int(self.state[cid]["bits"])
                    if iv is not None and snap["D_U"] in (0, 1):
                        delta = 1 if snap["D_U"] == 0 else -1
                        self.state[cid]["bits"] = _int_to_bits((iv + delta) & 0xF, 4)
                    else:
                        self.state[cid]["bits"] = ["X"] * 4
                    if ev is not None and self.state[cid]["bits"] != old_b:
                        ev["state_changes"] += 1
                elif snap["LOAD_N"] == "X" or snap["CTEN_N"] == "X":
                    self._inc_event_map(cid, "blocked_by", f"LOAD_N={snap['LOAD_N']},CTEN_N={snap['CTEN_N']}")
                    self.state[cid]["bits"] = ["X"] * 4
                else:
                    if snap["LOAD_N"] != 1:
                        self._inc_event_map(cid, "blocked_by", f"LOAD_N={snap['LOAD_N']}")
                    if snap["CTEN_N"] != 0:
                        self._inc_event_map(cid, "blocked_by", f"CTEN_N={snap['CTEN_N']}")
            elif cname == "74HC194":
                self._record_edge_controls(cid, snap, ("CLR_N", "S1", "S0"))
                act194, _ = _classify_edge_action(cname, snap)
                self._inc_action(cid, act194)
                if snap["CLR_N"] == 1:
                    s0, s1 = snap["S0"], snap["S1"]
                    q = list(self.state[cid]["bits"])
                    if s1 == 0 and s0 == 0:
                        self._inc_event_map(cid, "blocked_by", "S1=0,S0=0(HOLD)")
                        nq = q
                    elif s1 == 0 and s0 == 1:
                        if ev is not None:
                            ev["enabled_edges"] += 1
                        dsr = snap["DSR"] if snap["DSR"] in (0, 1) else "X"
                        nq = [dsr, q[0], q[1], q[2]]
                    elif s1 == 1 and s0 == 0:
                        if ev is not None:
                            ev["enabled_edges"] += 1
                        dsl = snap["DSL"] if snap["DSL"] in (0, 1) else "X"
                        nq = [q[1], q[2], q[3], dsl]
                    elif s1 == 1 and s0 == 1:
                        if ev is not None:
                            ev["enabled_edges"] += 1
                            ev["load_events"] += 1
                        nq = [b if b in (0, 1) else "X" for b in snap["D"]]
                    else:
                        nq = ["X", "X", "X", "X"]
                    if ev is not None and nq != q:
                        ev["state_changes"] += 1
                    self.state[cid]["bits"] = nq
                else:
                    self._inc_event_map(cid, "blocked_by", f"CLR_N={snap['CLR_N']}")
            elif cname == "74HC374":
                if ev is not None:
                    ev["enabled_edges"] += 1
                self._inc_action(cid, "load")
                old_b = list(self.state[cid]["bits"])
                self.state[cid]["bits"] = [b if b in (0, 1) else "X" for b in snap["D"]]
                if ev is not None and self.state[cid]["bits"] != old_b:
                    ev["state_changes"] += 1

    def _reg_int_snapshot(self) -> dict[str, int | None]:
        out: dict[str, int | None] = {}
        for cid in self.state:
            cname = self.cn.comp_chips[cid]["name"]
            if cname == "74HC74":
                q = self.state[cid]["q"]
                out[cid] = int(q) if q in (0, 1) else None
            else:
                out[cid] = _bits_to_int(self.state[cid]["bits"])
        return out

    def _fire_posedges_once(
        self,
        *,
        prev_reg_ints: dict[str, int | None] | None = None,
        cur_reg_ints: dict[str, int | None] | None = None,
    ) -> bool:
        snaps = self._snapshot_seq_inputs()
        pending: list[tuple[str, str, dict[str, Any]]] = []
        for cid in self.state:
            cname = self.cn.comp_chips[cid]["name"]
            if cname == "74HC573":
                continue
            cur = self._pin_v(cid, "CLK")
            prv = self.prev_clk.get(cid, 0)
            if prv == 0 and cur == 1 and cid in snaps:
                pending.append((cid, cname, snaps[cid]))

        self._capture_clk_levels()
        if not pending:
            return False
        if self.track_events and prev_reg_ints is not None and cur_reg_ints is not None:
            changed_sources = [
                (scid, prev_reg_ints.get(scid), cur_reg_ints.get(scid))
                for scid in sorted(cur_reg_ints.keys())
                if prev_reg_ints.get(scid) != cur_reg_ints.get(scid)
                and prev_reg_ints.get(scid) is not None
                and cur_reg_ints.get(scid) is not None
            ]
            if changed_sources:
                for cid, _cname, _snap in pending:
                    if cid not in self.events:
                        continue
                    # P2-01: Filter to source registers actually in cid.CLK's combinational fanin cone!
                    clk_net = self.cn.get_pin_net(cid, "CLK")
                    cone_regs = self._clk_fanin_regs_cache.get(cid)
                    if cone_regs is None:
                        cone_regs = set()
                        if clk_net and clk_net not in ("VCC", "GND"):
                            q_nets = [clk_net]
                            seen_nets = {clk_net}
                            while q_nets:
                                cur_n = q_nets.pop(0)
                                for nd in self.cn.net_nodes.get(cur_n, []):
                                    if "." not in nd:
                                        continue
                                    dcid, dp = nd.split(".", 1)
                                    comp_d = self.cn.comps.get(dcid)
                                    dchip = self.cn.comp_chips.get(dcid)
                                    if not comp_d or not dchip:
                                        continue
                                    pinfo = resolve_pin(comp_d, dp)
                                    if not pinfo or pinfo.get("dir") not in ("out", "inout"):
                                        continue
                                    if dchip["name"] in SEQ_CHIPS:
                                        cone_regs.add(dcid)
                                        continue
                                    upins = dchip["units"].get(comp_d["unit"], {})
                                    for ip, info in upins.items():
                                        if ip.upper() == dp.upper() or info.get("dir") not in ("in", "inout"):
                                            continue
                                        inet = self.cn.get_pin_net(dcid, ip)
                                        if inet and inet not in ("VCC", "GND") and inet not in seen_nets:
                                            seen_nets.add(inet)
                                            q_nets.append(inet)
                        self._clk_fanin_regs_cache[cid] = cone_regs
                    trig_map = self.events[cid]["derived_clk_triggers"]
                    for scid, ov, nv in changed_sources:
                        if scid == cid:
                            continue
                        if cone_regs and scid not in cone_regs:
                            continue
                        key = f"{scid}:{ov}->{nv}"
                        trig_map[key] = trig_map.get(key, 0) + 1
        self._apply_posedge_updates(pending)
        return True

    def _propagate_ripple_edges(
        self,
        input_vals: dict[str, int],
        *,
        pre_step_regs: dict[str, int | None] | None = None,
    ) -> bool:
        """Event-driven ripple clock propagation until quiescence (cap: MAX_RIPPLE_EVENTS)."""
        prev_regs = pre_step_regs if pre_step_regs is not None else self._reg_int_snapshot()
        for _ in range(MAX_RIPPLE_EVENTS):
            cur_regs = self._reg_int_snapshot()
            fired = self._fire_posedges_once(prev_reg_ints=prev_regs, cur_reg_ints=cur_regs)
            prev_regs = cur_regs
            self.settle(input_vals)
            if not self.converged:
                return False
            if not fired:
                return True
        self.ripple_error = f"行波时钟级联超过最大上限 ({MAX_RIPPLE_EVENTS})，可能存在时钟反馈振荡回路"
        return False

    def apply_explicit_step(
        self,
        target_in: dict[str, int | str],
        clock_names: list[str],
    ) -> None:
        """Apply one explicit-clock input vector with authentic pre-edge primary clock sampling.

        Holds primary clocks at their previous settled levels while non-clock setup inputs settle,
        snapshots all sequential inputs before rising primary clock edges, fires simultaneous
        primary-clock updates, then settles full target_in and propagates derived/ripple edges.
        """
        prev_prim_clk = {
            ck: (
                v
                if (v := self.net_val.get(self.cn.node_to_net.get(ck, ck), 0)) in (0, 1)
                else 0
            )
            for ck in clock_names
        }
        setup_in = dict(target_in)
        for ck in clock_names:
            setup_in[ck] = prev_prim_clk[ck]

        pre_setup_regs = self._reg_int_snapshot()
        self.settle(setup_in)
        self._propagate_ripple_edges(setup_in, pre_step_regs=pre_setup_regs)
        pre_edge_snaps = self._snapshot_seq_inputs()
        pre_step_regs = self._reg_int_snapshot()

        rising_ck_nets = {
            self.cn.node_to_net.get(ck, ck)
            for ck in clock_names
            if prev_prim_clk.get(ck) == 0 and target_in.get(ck) == 1
        }
        if rising_ck_nets:
            prim_pending: list[tuple[str, str, dict[str, Any]]] = []
            for cid in self.state:
                cname = self.cn.comp_chips[cid]["name"]
                if cname == "74HC573":
                    continue
                cnet = self.cn.get_pin_net(cid, "CLK")
                if cnet in rising_ck_nets and self.prev_clk.get(cid, 0) == 0 and cid in pre_edge_snaps:
                    prim_pending.append((cid, cname, pre_edge_snaps[cid]))
                    self.prev_clk[cid] = 1
            if prim_pending:
                self._apply_posedge_updates(prim_pending)

        self.settle(target_in)
        self._propagate_ripple_edges(target_in, pre_step_regs=pre_step_regs)
        self._sample_async_phase_events()

    def step_clock(
        self,
        input_vals: dict[str, int],
        clock_names: list[str],
    ) -> tuple[dict[str, int | str], dict[str, str], dict[str, int | str], dict[str, str]]:
        """Execute one full clock cycle (CLK: 0 -> 1 -> 0) with authentic pre-edge sampling.

        Primary-clocked chips sample setup inputs from the settled CLK=0 phase (so synchronous
        cascades like 74HC191 RCO_N->CTEN_N observe pre-edge RCO_N=0 before CLK rises), while
        derived/ripple clocks (like RCO_N->next CLK or inverted clocks on CLK 1->0) fire cleanly
        via _propagate_ripple_edges() without ever overwriting real rising transitions.
        """
        low_in = dict(input_vals)
        for ck in clock_names:
            low_in[ck] = 0
        pre_enter_regs = self._reg_int_snapshot()
        self.settle(low_in)
        self._propagate_ripple_edges(low_in, pre_step_regs=pre_enter_regs)
        if self._edge_before:
            for cid, before in self._edge_before.items():
                if self.track_events and cid in self.events:
                    self.events[cid]["visible_changes"] += int(before != self.state[cid])
            self._edge_before.clear()
        self._sample_async_phase_events(phase=False)
        self._last_pre_out = self.read_outputs()
        self._last_pre_nets = {nm: str(self.net_val.get(nm, "X")) for nm in self.cn.net_nodes}
        self._last_pre_regs = self.get_state_bits_map()
        self._last_pre_obs = self.read_observables() if self._has_observables else None
        pre_edge_snaps = self._snapshot_seq_inputs()
        pre_step_regs = self._reg_int_snapshot()

        high_in = dict(input_vals)
        for ck in clock_names:
            high_in[ck] = 1

        # 1. Simultaneously fire all sequential elements directly driven by a primary rising clock
        prim_clk_nets = {self.cn.node_to_net.get(ck, ck) for ck in clock_names}
        prim_pending: list[tuple[str, str, dict[str, Any]]] = []
        for cid in self.state:
            cname = self.cn.comp_chips[cid]["name"]
            if cname == "74HC573":
                continue
            cnet = self.cn.get_pin_net(cid, "CLK")
            if cnet in prim_clk_nets and self.prev_clk.get(cid, 0) == 0 and cid in pre_edge_snaps:
                prim_pending.append((cid, cname, pre_edge_snaps[cid]))
                self.prev_clk[cid] = 1
        if prim_pending:
            self._apply_posedge_updates(prim_pending)

        # 2. Propagate combinational outputs & any derived/ripple clocks during CLK=1
        self.settle(high_in)
        self._propagate_ripple_edges(high_in, pre_step_regs=pre_step_regs)
        self._sample_async_phase_events()
        high_out = self.read_outputs()
        high_regs = self.get_state_bits_map()
        self._last_high_nets = {nm: str(self.net_val.get(nm, "X")) for nm in self.cn.net_nodes}
        self._last_high_obs = self.read_observables() if self._has_observables else None

        # 3. CLK=0 phase
        pre_low_regs = self._reg_int_snapshot()
        self.settle(low_in)
        self._propagate_ripple_edges(low_in, pre_step_regs=pre_low_regs)
        self._sample_async_phase_events()
        low_out = self.read_outputs()
        low_regs = self.get_state_bits_map()
        return high_out, high_regs, low_out, low_regs

    def read_observables(self) -> dict[str, Any]:
        """Read-only observation of physical peripheral displays (SEG7_CC/SEG7_CA/LED) and 74HC48 decoders.

        Does NOT alter electrical structure, netlist fingerprint, or inventory.
        """
        decoders: dict[str, dict[str, Any]] = {}
        dec_out_net_to_id: dict[str, str] = {}
        for cid, chip in self.cn.comp_chips.items():
            if chip["name"] != "74HC48":
                continue
            lt_n = self._pin_v(cid, "LT_N")
            rbi_n = self._pin_v(cid, "RBI_N")
            ext_bi = self._pin_v(cid, "BI_RBO_N")
            abcd = [self._pin_v(cid, p) for p in ("A", "B", "C", "D")]
            bcd = _bits_to_int(abcd)
            rbo_low = lt_n == 1 and rbi_n == 0 and bcd == 0
            if ext_bi == 0 and not rbo_low:
                mode = "blanked"
            elif rbo_low:
                mode = "rbo_blanked"
            elif lt_n == 0:
                mode = "lamp_test"
            elif bcd is None:
                mode = "unknown"
            else:
                mode = "active"
            decoders[cid] = {"mode": mode, "bcd": bcd, "lt_n": lt_n, "rbi_n": rbi_n, "bi_rbo_n": ext_bi}
            for sname in _SEG_NAMES:
                snet = self.cn.get_pin_net(cid, sname)
                if snet:
                    dec_out_net_to_id[snet] = cid

        displays: dict[str, dict[str, Any]] = {}
        leds: dict[str, int | str] = {}
        for comp in self.cn.netlist.get("components") or []:
            cid = comp["id"]
            chip = self.cn.comp_chips.get(cid)
            if not chip:
                continue
            cname = chip["name"]
            if cname in ("SEG7_CC", "SEG7_CA"):
                com_v = self._pin_v(cid, "COM")
                active_seg = 1 if cname == "SEG7_CC" else 0
                active_com = 0 if cname == "SEG7_CC" else 1
                raw_segs = [self._pin_v(cid, p) for p in _SEG_NAMES]
                # Identify upstream 74HC48 if any drives segment lines (direct or through RES)
                src_dec: str | None = None
                for sname in _SEG_NAMES:
                    snet = self.cn.get_pin_net(cid, sname)
                    if snet and snet in dec_out_net_to_id:
                        src_dec = dec_out_net_to_id[snet]
                        break
                    if snet:
                        for nd in self.cn.net_nodes.get(snet, []):
                            if "." in nd:
                                rcid, rp = nd.split(".", 1)
                                if self.cn.comp_chips.get(rcid, {}).get("name") == "RES":
                                    other = "P2" if rp.upper() == "P1" else ("P1" if rp.upper() == "P2" else ("B" if rp.upper() == "A" else "A"))
                                    onet = self.cn.get_pin_net(rcid, other)
                                    if onet and onet in dec_out_net_to_id:
                                        src_dec = dec_out_net_to_id[onet]
                                        break
                        if src_dec:
                            break
                dec_info = decoders.get(src_dec) if src_dec else None
                if com_v in ("X", "Z") or com_v not in (0, 1):
                    displays[cid] = {
                        "chip": cname,
                        "label": comp.get("label", ""),
                        "kind": "inactive" if com_v == "Z" else "unknown",
                        "symbol": "-" if com_v == "Z" else "?",
                        "bcd_input": dec_info["bcd"] if dec_info else None,
                    }
                    continue
                if com_v != active_com:
                    displays[cid] = {
                        "chip": cname,
                        "label": comp.get("label", ""),
                        "kind": "inactive",
                        "symbol": "-",
                        "bcd_input": dec_info["bcd"] if dec_info else None,
                    }
                    continue
                if any(v not in (0, 1) for v in raw_segs):
                    displays[cid] = {
                        "chip": cname,
                        "label": comp.get("label", ""),
                        "kind": "unknown",
                        "symbol": "?",
                        "segments": "".join(str(v) for v in raw_segs),
                        "bcd_input": dec_info["bcd"] if dec_info else None,
                    }
                    continue
                lit = tuple(1 if v == active_seg else 0 for v in raw_segs)
                if dec_info and dec_info["mode"] == "lamp_test" and lit == (1, 1, 1, 1, 1, 1, 1):
                    kind, sym = "lamp_test", "8(LT)"
                elif lit == (0, 0, 0, 0, 0, 0, 0):
                    kind, sym = "blank", "_"
                elif lit in _SEG7_PATTERN_TO_DIGIT:
                    kind, sym = "decimal", _SEG7_PATTERN_TO_DIGIT[lit]
                elif lit in _SEG48_NON_DEC_PATTERNS:
                    nd_code = _SEG48_NON_DEC_PATTERNS[lit]
                    kind, sym = "non_decimal", f"[{nd_code}]"
                else:
                    kind, sym = "invalid_seg", f"[seg:{''.join(str(b) for b in lit)}]"
                displays[cid] = {
                    "chip": cname,
                    "label": comp.get("label", ""),
                    "kind": kind,
                    "symbol": sym,
                    "bcd_input": dec_info["bcd"] if dec_info else None,
                    "decoder": src_dec,
                    "decoder_mode": dec_info["mode"] if dec_info else None,
                }
            elif cname == "LED":
                va, vk = self._pin_v(cid, "A"), self._pin_v(cid, "K")
                if va not in (0, 1) or vk not in (0, 1):
                    leds[cid] = "X"
                else:
                    leds[cid] = 1 if (va == 1 and vk == 0) else 0
        return {"displays": displays, "leds": leds, "decoders": decoders}

    def read_outputs(self) -> dict[str, int | str]:
        res: dict[str, int | str] = {}
        for out in self.cn.outputs:
            nm = out["name"]
            net = out["net"]
            if net in self.net_val:
                res[nm] = self.net_val[net]
            elif net in self.cn.node_to_net:
                res[nm] = self.net_val.get(self.cn.node_to_net[net], "Z")
            else:
                res[nm] = "Z"
        return res


def _detect_mode(cn: _CompiledNetlist, requested: str) -> str:
    req = (requested or "auto").strip().lower()
    if req in ("combinational", "comb"):
        return "combinational"
    if req in ("sequential", "seq"):
        return "sequential"
    has_seq = any(chip["name"] in SEQ_CHIPS for chip in cn.comp_chips.values())
    return "sequential" if has_seq else "combinational"


def _find_main_cycle(seq: list[str]) -> tuple[int | None, list[str]]:
    """Find repeating deterministic cycle (refuses unknown 'X'/'Z' states as valid cycles!)."""
    n = len(seq)
    for period in range(1, n):
        start = n - period
        if start - period >= 0 and seq[start:n] == seq[start - period:start]:
            cand = seq[start:n]
            if any(("X" in s or "Z" in s) for s in cand):
                return None, []
            return period, cand
    seen: dict[str, int] = {}
    for i, s in enumerate(seq):
        if "X" in s or "Z" in s:
            continue
        if s in seen:
            cand = seq[seen[s]:i]
            if any(("X" in x or "Z" in x) for x in cand):
                return None, []
            return i - seen[s], cand
        seen[s] = i
    return None, []


def _state_control_inputs(cn, registers, signals):
    """Trace register fan-in, excluding power rails and primary signals used only for output decoding."""
    needed = set(registers)
    nets = set()
    while True:
        for node, pin in cn.pin_meta.items():
            if node.split('.', 1)[0] in needed and pin.get('dir') not in ('out', 'power'):
                net_nm = cn.node_to_net.get(node, node)
                if net_nm not in ('VCC', 'GND'):
                    nets.add(net_nm)
        drivers = {
            cid
            for node, pin in cn.pin_meta.items()
            if (cid := node.split('.', 1)[0])
            and cn.node_to_net.get(node, node) in nets
            and (
                pin.get('dir') in ('out', 'inout')
                or (pin.get('dir') == 'passive' and cn.comp_chips.get(cid, {}).get('name') == 'RES')
            )
        }
        if drivers <= needed:
            return sorted(name for name in signals if cn.node_to_net.get(name, name) in nets)
        needed.update(drivers)


def _probe_self_start(
    cn: _CompiledNetlist,
    base_inputs: dict[str, int],
    clock_names: list[str],
    main_cycle: list[str],
) -> dict[str, Any]:
    """Probe unused states of sequential circuits with honest exhaustive/inconclusive reporting."""
    seq_cids = sorted(cid for cid, c in cn.comp_chips.items() if c["name"] in SEQ_CHIPS)
    if not seq_cids:
        return {
            "checked": False,
            "is_self_starting": None,
            "exhaustive": False,
            "states_checked": 0,
            "total_states": 0,
            "main_cycle": [],
            "converging_states": {},
            "trapped_states": {},
            "inconclusive_states": {},
            "summary": "无时序器件",
        }

    ranges: list[int] = []
    for cid in seq_cids:
        cname = cn.comp_chips[cid]["name"]
        if cname == "74HC74":
            ranges.append(2)
        elif cname in ("74HC161", "74HC191", "74HC194"):
            ranges.append(16)
        else:
            ranges.append(256)

    total = 1
    for r in ranges:
        total *= r

    main_set = set(main_cycle)
    if not main_set:
        return {
            "checked": False,
            "is_self_starting": None,
            "exhaustive": False,
            "states_checked": 0,
            "total_states": total,
            "main_cycle": [],
            "converging_states": {},
            "trapped_states": {},
            "inconclusive_states": {},
            "summary": "未能从仿真序列中识别出稳定主循环，无法完成自启动检测",
        }

    if total <= 64:
        candidates = list(itertools.product(*(range(r) for r in ranges)))
        exhaustive = True
        note = ""
    else:
        # Sample up to 64 states (guaranteed to include all-0 and all-1)
        all_zero = tuple(0 for _ in ranges)
        all_max = tuple(r - 1 for r in ranges)
        picked = [all_zero, all_max]
        for tup in itertools.islice(itertools.product(*(range(r) for r in ranges)), 64):
            if tup not in picked and len(picked) < 64:
                picked.append(tup)
        candidates = picked
        exhaustive = False
        note = f"(状态总数 {total} > 64，仅抽样检测 {len(candidates)} 个状态，结论非穷举)"

    def _fmt(sim: _Simulator) -> str:
        return "".join(sim.get_state_bits_map().values())

    converging: dict[str, list[str]] = {}
    trapped: dict[str, list[str]] = {}
    inconclusive: dict[str, list[str]] = {}
    max_steps = min(max(total + 2, 16), 40)

    # Reuse one _Simulator instance and memoize deterministic transitions for huge speedup
    sim = _Simulator(cn)
    trans_cache: dict[str, str] = {}

    for st in candidates:
        sim.net_val = {nm: "X" for nm in cn.net_nodes}
        sim.net_val["VCC"] = 1
        sim.net_val["GND"] = 0
        sim.prev_clk = {}
        sim.ever_unconverged = False
        sim.all_unconverged_nets.clear()
        sim.ripple_error = ""
        sim.set_state_tuple(st)
        sim.settle(base_inputs)
        start_s = _fmt(sim)
        if start_s in main_set:
            continue
        path = [start_s]
        hit_main = False
        hit_cycle = False
        cur_s = start_s
        for _ in range(max_steps):
            if cur_s in trans_cache:
                nxt = trans_cache[cur_s]
            else:
                sim.step_clock(base_inputs, clock_names)
                nxt = _fmt(sim)
                if "X" not in cur_s and "X" not in nxt:
                    trans_cache[cur_s] = nxt
            path.append(nxt)
            cur_s = nxt
            if nxt in main_set:
                hit_main = True
                break
            if nxt in path[:-1]:
                hit_cycle = True
                break
        if hit_main:
            converging[start_s] = path
        elif hit_cycle:
            trapped[start_s] = path
        else:
            inconclusive[start_s] = path

    if trapped:
        is_self: bool | None = False
        summary = (
            f"存在 {len(trapped)} 个不能自启动的锁死/副循环状态: "
            f"{', '.join(sorted(trapped.keys())[:8])} {note}".strip()
        )
    elif exhaustive and not inconclusive:
        is_self = True
        summary = (
            f"具备自启动能力（穷举全部 {total} 个状态）："
            f"全部 {len(converging)} 个无效状态均收敛回主循环 {'->'.join(main_cycle)}"
        )
    else:
        is_self = None
        summary = (
            f"自启动结论待定：已检测 {len(candidates)}/{total} 个状态，"
            f"未发现锁死态，但存在 {len(inconclusive)} 个未收敛态 {note}".strip()
        )

    return {
        "checked": True,
        "is_self_starting": is_self,
        "exhaustive": exhaustive,
        "states_checked": len(candidates),
        "total_states": total,
        "main_cycle": main_cycle,
        "converging_states": converging,
        "trapped_states": trapped,
        "inconclusive_states": inconclusive,
        "summary": summary,
    }


def _summarize_observables(
    obs_samples: list[dict[str, Any]],
    cn: _CompiledNetlist,
) -> dict[str, Any] | None:
    """Aggregate read-only physical display (SEG7_CC/SEG7_CA/LED) and 74HC48 decoder observations."""
    display_order = [
        c["id"]
        for c in (cn.netlist.get("components") or [])
        if cn.comp_chips.get(c["id"], {}).get("name") in ("SEG7_CC", "SEG7_CA")
    ]
    led_order = [
        c["id"]
        for c in (cn.netlist.get("components") or [])
        if cn.comp_chips.get(c["id"], {}).get("name") == "LED"
    ]
    dec_order = [
        c["id"]
        for c in (cn.netlist.get("components") or [])
        if cn.comp_chips.get(c["id"], {}).get("name") == "74HC48"
    ]
    if not display_order and not led_order and not dec_order:
        return None

    disp_stats: dict[str, dict[str, Any]] = {}
    for cid in display_order:
        comp = cn.comps.get(cid) or {}
        disp_stats[cid] = {
            "chip": cn.comp_chips[cid]["name"],
            "label": comp.get("label", ""),
            "decimal_ticks": 0,
            "non_decimal_ticks": 0,
            "invalid_seg_ticks": 0,
            "blank_ticks": 0,
            "inactive_ticks": 0,
            "lamp_test_ticks": 0,
            "unknown_ticks": 0,
            "seen_symbols": [],
            "first_non_decimal": None,
            "first_invalid_seg": None,
            "first_unknown": None,
        }
    seen_sym_sets: dict[str, set[str]] = {cid: set() for cid in display_order}

    led_stats: dict[str, dict[str, Any]] = {
        cid: {"on_ticks": 0, "off_ticks": 0, "unknown_ticks": 0, "transitions": 0}
        for cid in led_order
    }
    prev_led: dict[str, int | str] = {}

    dec_stats: dict[str, dict[str, Any]] = {
        cid: {
            "active_ticks": 0,
            "valid_bcd_ticks": 0,
            "non_decimal_bcd_ticks": 0,  # 10..14
            "blank_code15_ticks": 0,     # 15 (blanking code)
            "lamp_test_ticks": 0,
            "blanked_ticks": 0,
            "unknown_ticks": 0,
            "non_decimal_codes_seen": [],
            "first_non_decimal_tick": None,
        }
        for cid in dec_order
    }
    dec_nd_sets: dict[str, set[int]] = {cid: set() for cid in dec_order}

    display_sequence: list[str] = []
    display_samples: list[dict[str, str]] = []
    first_anomaly: dict[str, Any] | None = None

    for tick, obs in enumerate(obs_samples):
        if not isinstance(obs, dict):
            continue
        d_map = obs.get("displays") or {}
        if display_order:
            parts: list[str] = []
            sample_row: dict[str, str] = {}
            for cid in display_order:
                info = d_map.get(cid) or {}
                kind = str(info.get("kind") or "unknown")
                sym = str(info.get("symbol") or "?")
                parts.append(sym)
                sample_row[cid] = sym
                st = disp_stats[cid]
                if kind == "decimal":
                    st["decimal_ticks"] += 1
                elif kind == "non_decimal":
                    st["non_decimal_ticks"] += 1
                    if st["first_non_decimal"] is None:
                        st["first_non_decimal"] = {"tick": tick, "symbol": sym, "bcd_input": info.get("bcd_input")}
                    if first_anomaly is None:
                        first_anomaly = {"code": "DISPLAY_NON_DECIMAL_SYMBOL", "tick": tick, "display": cid, "symbol": sym, "bcd_input": info.get("bcd_input")}
                elif kind == "invalid_seg":
                    st["invalid_seg_ticks"] += 1
                    if st["first_invalid_seg"] is None:
                        st["first_invalid_seg"] = {"tick": tick, "symbol": sym}
                    if first_anomaly is None:
                        first_anomaly = {"code": "DISPLAY_INVALID_SEGMENT", "tick": tick, "display": cid, "symbol": sym}
                elif kind == "blank":
                    st["blank_ticks"] += 1
                elif kind == "inactive":
                    st["inactive_ticks"] += 1
                elif kind == "lamp_test":
                    st["lamp_test_ticks"] += 1
                else:
                    st["unknown_ticks"] += 1
                    if st["first_unknown"] is None:
                        st["first_unknown"] = {"tick": tick, "symbol": sym}
                    if first_anomaly is None:
                        first_anomaly = {"code": "DISPLAY_UNKNOWN", "tick": tick, "display": cid, "symbol": sym}
                if sym not in seen_sym_sets[cid] and len(st["seen_symbols"]) < 18:
                    seen_sym_sets[cid].add(sym)
                    st["seen_symbols"].append(sym)
            display_sequence.append("".join(parts))
            display_samples.append(sample_row)

        l_map = obs.get("leds") or {}
        for cid in led_order:
            lv = l_map.get(cid, "X")
            st = led_stats[cid]
            if lv == 1:
                st["on_ticks"] += 1
            elif lv == 0:
                st["off_ticks"] += 1
            else:
                st["unknown_ticks"] += 1
            if cid in prev_led and prev_led[cid] != lv:
                st["transitions"] += 1
            prev_led[cid] = lv

        dec_map = obs.get("decoders") or {}
        for cid in dec_order:
            dinfo = dec_map.get(cid) or {}
            dmode = dinfo.get("mode")
            bcd = dinfo.get("bcd")
            st = dec_stats[cid]
            if dmode == "lamp_test":
                st["lamp_test_ticks"] += 1
            elif dmode in ("blanked", "rbo_blanked"):
                st["blanked_ticks"] += 1
            elif dmode == "unknown" or bcd is None:
                st["unknown_ticks"] += 1
            else:
                st["active_ticks"] += 1
                if 0 <= bcd <= 9:
                    st["valid_bcd_ticks"] += 1
                elif bcd == 15:
                    st["blank_code15_ticks"] += 1
                else:
                    st["non_decimal_bcd_ticks"] += 1
                    dec_nd_sets[cid].add(bcd)
                    if st["first_non_decimal_tick"] is None:
                        st["first_non_decimal_tick"] = tick

    for cid in dec_order:
        dec_stats[cid]["non_decimal_codes_seen"] = sorted(dec_nd_sets[cid])

    total_non_dec = sum(s["non_decimal_ticks"] for s in disp_stats.values())
    total_invalid_seg = sum(s["invalid_seg_ticks"] for s in disp_stats.values())
    total_unknown_disp = sum(s["unknown_ticks"] for s in disp_stats.values())
    total_dec_oor = sum(s["non_decimal_bcd_ticks"] for s in dec_stats.values())

    findings: list[dict[str, Any]] = []
    for cid, st in dec_stats.items():
        if st["non_decimal_bcd_ticks"] > 0:
            findings.append({
                "code": "BCD_DECODER_OUT_OF_RANGE",
                "component": cid,
                "chip": "74HC48",
                "non_decimal_ticks": st["non_decimal_bcd_ticks"],
                "codes_seen": st["non_decimal_codes_seen"],
                "first_tick": st["first_non_decimal_tick"],
                "fact": (
                    f"74HC48 译码器 {cid} 在有效显示阶段出现 {st['non_decimal_bcd_ticks']} 拍非十进制 BCD 输入 "
                    f"{st['non_decimal_codes_seen']}（首次见于第 {st['first_non_decimal_tick']} 拍），数码管将显示非数字特殊段码。"
                ),
            })
    for cid, st in disp_stats.items():
        if st["invalid_seg_ticks"] > 0:
            findings.append({
                "code": "DISPLAY_INVALID_SEGMENT",
                "component": cid,
                "chip": st["chip"],
                "invalid_seg_ticks": st["invalid_seg_ticks"],
                "first": st["first_invalid_seg"],
                "fact": f"数码管 {cid} 出现 {st['invalid_seg_ticks']} 拍未识别七段码（首次见于第 {st['first_invalid_seg']['tick']} 拍: {st['first_invalid_seg']['symbol']}），请核对段线 a~g 接线与共阴/共阳极性。",
            })
        if st["unknown_ticks"] > 0:
            findings.append({
                "code": "DISPLAY_UNKNOWN",
                "component": cid,
                "chip": st["chip"],
                "unknown_ticks": st["unknown_ticks"],
                "first": st["first_unknown"],
                "fact": f"数码管 {cid} 存在 {st['unknown_ticks']} 拍未知电平 (X/Z)，无法确认有效显示。",
            })

    return {
        "has_displays": bool(display_order),
        "display_order": display_order,
        "displays": disp_stats,
        "leds": led_stats,
        "decoders": dec_stats,
        "display_sequence": display_sequence,
        "display_samples": display_samples,
        "total_ticks": len(obs_samples),
        "total_non_decimal_ticks": total_non_dec,
        "total_invalid_seg_ticks": total_invalid_seg,
        "total_unknown_display_ticks": total_unknown_disp,
        "total_decoder_non_decimal_ticks": total_dec_oor,
        "first_anomaly": first_anomaly,
        "findings": findings,
    }


def _build_transition_snapshots(
    run_states: list[dict[str, Any]],
    display_sequence: list[str] | None = None,
    max_rows: int = 18,
) -> list[dict[str, Any]]:
    """Build a compact, globally capped, deduplicated decimal boundary snapshot table.

    Includes:
      - First 6 run ticks (so per-tick anomalies like an uncoupled high stage show immediately at t=1)
      - First value change & first wrap-around (value decrease) window (t-1, t, t+1) for each register
      - Closing tick of the run
    Capped strictly at max_rows so fast-toggling registers never explode context.
    """
    n = len(run_states)
    if n == 0:
        return []
    dec_rows: list[dict[str, int | str]] = []
    for st in run_states:
        rmap: dict[str, int | str] = {}
        for cid, bstr in (st.get("regs") or {}).items():
            s = str(bstr)
            if s and all(ch in "01" for ch in s):
                rmap[cid] = int(s, 2)
            else:
                rmap[cid] = s
        dec_rows.append(rmap)

    picks: set[int] = set(range(min(6, n)))
    picks.add(n - 1)
    all_cids = list(dec_rows[0].keys()) if dec_rows else []
    for cid in all_cids:
        first_change_idx: int | None = None
        first_wrap_idx: int | None = None
        for t in range(1, n):
            prev_v = dec_rows[t - 1].get(cid)
            cur_v = dec_rows[t].get(cid)
            if prev_v != cur_v:
                if first_change_idx is None:
                    first_change_idx = t
                if isinstance(prev_v, int) and isinstance(cur_v, int) and cur_v < prev_v and first_wrap_idx is None:
                    first_wrap_idx = t
            if first_change_idx is not None and first_wrap_idx is not None:
                break
        for idx in (first_change_idx, first_wrap_idx):
            if idx is not None:
                for off in (-1, 0, 1):
                    cand = idx + off
                    if 0 <= cand < n:
                        picks.add(cand)

    ordered = sorted(picks)
    if len(ordered) > max_rows:
        # Preserve head (first 4), tail (last 2), and evenly spaced boundary points
        head = ordered[:4]
        tail = ordered[-2:]
        mid = ordered[4:-2]
        slots = max(0, max_rows - len(head) - len(tail))
        if slots and mid:
            step = max(1, len(mid) / slots)
            chosen_mid = [mid[min(len(mid) - 1, int(i * step))] for i in range(slots)]
        else:
            chosen_mid = []
        ordered = sorted(set(head + chosen_mid + tail))[:max_rows]

    out: list[dict[str, Any]] = []
    for t in ordered:
        row: dict[str, Any] = {
            "t": t,
            "run_tick": t,
            "cycle": run_states[t].get("cycle", t),
            "regs": dec_rows[t],
        }
        if display_sequence and t < len(display_sequence):
            row["display"] = display_sequence[t]
        out.append(row)
    return out


_CONTROL_PINS = ("CLK", "CLR_N", "PRE_N", "LD_N", "LOAD_N", "ENP", "ENT",
                 "CTEN_N", "D_U", "S0", "S1", "RCO", "RCO_N", "MAX_MIN")


def build_first_failure_pin_window(sim_res: dict[str, Any], first_failure: dict[str, Any], *,
                                   before: int = 2, after: int = 1) -> dict[str, Any] | None:
    states = sim_res.get("states") or []
    traces = sim_res.get("net_traces") or {}
    if not states or not traces or not first_failure:
        return None
    runs = [idx for idx, row in enumerate(states) if row.get("phase") == "run"]
    run_ticks = {idx: tick for tick, idx in enumerate(runs)}
    example = first_failure.get("counterexample") or {}
    fail_idx = None
    for source in (first_failure, example, example.get("first") if isinstance(example, dict) else None):
        if not isinstance(source, dict):
            continue
        cycle = source.get("mismatch_cycle", source.get("cycle"))
        if type(cycle) is int:
            fail_idx = next((idx for idx, row in enumerate(states) if row["cycle"] == cycle), None)
            break
        tick = next((source[key] for key in ("run_tick", "tick", "first_failure_tick", "at_tick")
                     if type(source.get(key)) is int), None)
        if tick is not None:
            fail_idx = runs[tick] if 0 <= tick < len(runs) else None
            break
    if fail_idx is None:
        return None
    pins = {cid: {pin: mapping[pin] for pin in _CONTROL_PINS if pin in mapping}
            for cid, mapping in list((sim_res.get("reg_pin_map") or {}).items())[:8]}
    ticks = []
    start = max(0, fail_idx - min(3, max(0, before)))
    for idx in range(start, min(len(states), start + 4, fail_idx + max(0, after) + 1)):
        row = states[idx]
        ticks.append({"cycle": row["cycle"], "run_tick": run_ticks.get(idx), "phase": row["phase"],
                      "inputs": row["inputs"], "outputs": dict(list(row["outputs"].items())[:8]),
                      "regs": row["regs"], "reg_pins": {
                          cid: {pin: traces[net][idx] if net in traces else "X" for pin, net in mapping.items()}
                          for cid, mapping in pins.items()}})
    return {"fail_cycle": states[fail_idx]["cycle"], "fail_run_tick": run_ticks.get(fail_idx),
            "window_cycles": [row["cycle"] for row in ticks], "pin_nets": pins, "ticks": ticks}


def probe_sim_signals(sim_res: dict[str, Any], signals: list[str], *, offset: int = 0,
                      limit: int = 32, run_only: bool = False, netlist: dict | None = None,
                      resolution: str = "cycle") -> dict[str, Any]:
    states = sim_res.get("states") or []
    res_norm = str(resolution or "cycle").strip().lower()
    if res_norm not in ("cycle", "half_cycle"):
        return {"ok": False, "reason": "probe_resolution 仅支持 'cycle' 或 'half_cycle'"}
    if res_norm == "half_cycle":
        hc_traces = sim_res.get("half_cycle_net_traces") or {}
        if not hc_traces:
            return {"ok": False, "reason": "当前仿真未生成半周期轨迹（仅自动时钟时序仿真支持 half_cycle 探针）"}
        if not isinstance(signals, list) or len(signals) > 16 or not all(isinstance(s, str) for s in signals):
            return {"ok": False, "reason": "probe_signals 需要最多 16 个字符串"}
        total_hc = min((len(v) for v in hc_traces.values()), default=0)
        offset, limit = max(0, offset), max(1, min(limit, 64))
        end_hc = min(total_hc, offset + limit)
        regs = sim_res.get("reg_pin_map") or {}
        lookup = {name.casefold(): name for name in hc_traces}
        if netlist:
            compiled = _CompiledNetlist(netlist)
            lookup.update({node.casefold(): net for node, net in compiled.node_to_net.items() if "." in node})
        lookup.update({f"{cid}.{pin}".casefold(): net for cid, mapping in regs.items()
                       for pin, net in mapping.items() if pin != "_chip"})
        channels, unresolved = {}, []
        for query in signals:
            cid = next((key for key in regs if key.casefold() == query.casefold()), None)
            labels = [query]
            if cid and query.casefold() not in lookup:
                labels = [f"{cid}.{pin}" for pin in _CONTROL_PINS if regs[cid].get(pin) in hc_traces]
            if not labels:
                unresolved.append(query)
            for label in labels:
                net = label if label in hc_traces else lookup.get(label.casefold())
                if net not in hc_traces or (len(channels) >= 24 and label not in channels):
                    unresolved.append(label)
                    continue
                wave = hc_traces[net][offset:end_hc]
                channels[label] = {"net": net, "waveform": wave,
                                   "toggles": sum(left != right for left, right in zip(wave, wave[1:]))}
        return {"ok": True, "resolution": "half_cycle", "offset": offset, "limit": limit, "total_half_cycles": total_hc,
                "clk_phases": [k % 2 for k in range(offset, end_hc)], "signals": channels, "unresolved": unresolved}
    traces = sim_res.get("net_traces") or {}
    if not traces:
        return {"ok": False, "reason": "请先调用 simulate_netlist 生成最新内部波形轨迹"}
    if not isinstance(signals, list) or len(signals) > 16 or not all(isinstance(s, str) for s in signals):
        return {"ok": False, "reason": "probe_signals 需要最多 16 个字符串"}
    offset, limit = max(0, offset), max(1, min(limit, 64))
    indices = [idx for idx, row in enumerate(states) if not run_only or row["phase"] == "run"]
    page = indices[offset:offset + limit]
    regs = sim_res.get("reg_pin_map") or {}
    lookup = {name.casefold(): name for name in traces}
    if netlist:
        compiled = _CompiledNetlist(netlist)
        lookup.update({node.casefold(): net for node, net in compiled.node_to_net.items() if "." in node})
    lookup.update({f"{cid}.{pin}".casefold(): net for cid, mapping in regs.items()
                   for pin, net in mapping.items() if pin != "_chip"})
    channels, unresolved = {}, []
    for query in signals:
        cid = next((key for key in regs if key.casefold() == query.casefold()), None)
        labels = [query]
        if cid and query.casefold() not in lookup:
            labels = [f"{cid}.{pin}" for pin in _CONTROL_PINS if regs[cid].get(pin) in traces]
        if not labels:
            unresolved.append(query)
        for label in labels:
            net = label if label in traces else lookup.get(label.casefold())
            if net not in traces or (len(channels) >= 24 and label not in channels):
                unresolved.append(label)
                continue
            wave = "".join(traces[net][idx] for idx in page)
            channels[label] = {"net": net, "waveform": wave,
                               "toggles": sum(left != right for left, right in zip(wave, wave[1:]))}
    return {"ok": True, "offset": offset, "limit": limit, "total_ticks": len(indices), "run_only": run_only,
            "cycles": [states[page[0]]["cycle"], states[page[-1]]["cycle"]] if page else [],
            "phase_list": [states[idx]["phase"] for idx in page], "signals": channels, "unresolved": unresolved}


def find_steady_minimal_period(
    seq: str,
    *,
    min_periods: int = 2,
    reject_any_unknown: bool = True,
) -> tuple[int | None, int]:
    """O(N) KMP prefix-function steady-state minimal period detector (longest valid tail).

    Reverses `seq` and computes one linear KMP prefix table `pi`. For each tail length `L`
    from `N` down to `2 * min_periods` (requiring `start = N - L <= N // 2`), the minimal
    period of `rev[:L]` is `p = L - pi[L - 1]`. Returns `(p, start)` for the longest valid
    steady tail having `p >= 2`, `L >= min_periods * p`, and both `'0'` and `'1'`, else `(None, 0)`.
    Conservatively rejects any `'X'`/`'Z'` when `reject_any_unknown=True`.
    """
    s = str(seq or "").strip().upper()
    n = len(s)
    mp = max(2, int(min_periods))
    if n < 2 * mp:
        return None, 0
    if reject_any_unknown and any(ch not in "01" for ch in s):
        return None, 0
    # Compute KMP prefix function once on reversed string: O(N) time & memory!
    rev = s[::-1]
    pi = [0] * n
    k = 0
    for i in range(1, n):
        while k > 0 and rev[i] != rev[k]:
            k = pi[k - 1]
        if rev[i] == rev[k]:
            k += 1
        pi[i] = k

    # Track prefix counts of '0'/'1' and first non-binary char in rev for O(1) checks
    first_bad = next((i for i, ch in enumerate(rev) if ch not in "01"), n)
    has0_at = next((i for i, ch in enumerate(rev) if ch == "0"), n)
    has1_at = next((i for i, ch in enumerate(rev) if ch == "1"), n)

    min_start = 0
    max_start = n // 2
    min_len = max(2 * mp, n - max_start)
    max_len = min(n, first_bad)
    for L in range(max_len, min_len - 1, -1):
        if has0_at >= L or has1_at >= L:
            continue
        p = L - pi[L - 1]
        if p >= 2 and L >= mp * p:
            # Verify both 0 and 1 appear within one period rev[:p]
            if has0_at < p and has1_at < p:
                start = n - L
                if start >= min_start:
                    return p, start
    return None, 0


def _steady_minimal_period(seq: str, *, min_periods: int = 2) -> tuple[int | None, int]:
    return find_steady_minimal_period(seq, min_periods=min_periods, reject_any_unknown=True)


def _analyze_output_period_metrics(
    hc_seqs: dict[str, str],
    fc_seqs: dict[str, str],
) -> dict[str, dict[str, Any]]:
    """Compute exact half-cycle period, uniform vs average division, duty cycle, and aliasing warnings."""
    out: dict[str, dict[str, Any]] = {}
    for nm, hc_raw in hc_seqs.items():
        hc = str(hc_raw or "").upper()
        fc = str(fc_seqs.get(nm) or "").upper()
        if not hc:
            continue
        pairs = len(hc) // 2
        # Rising-edge transitions: CLK 0->1 (hc[2k] -> hc[2k+1]); Falling-edge transitions: CLK 1->0 (hc[2k+1] -> hc[2k+2])
        changes_on_rising = any(hc[2 * k] != hc[2 * k + 1] for k in range(pairs))
        changes_on_falling = any(hc[2 * k + 1] != hc[2 * (k + 1)] for k in range(pairs - 1))
        both_phases = bool(changes_on_rising and changes_on_falling)
        hc_p, hc_start = find_steady_minimal_period(hc, min_periods=2, reject_any_unknown=True)
        fc_p, _ = find_steady_minimal_period(fc, min_periods=2, reject_any_unknown=True)
        entry: dict[str, Any] = {
            "half_cycles": len(hc),
            "changes_on_rising_edge": changes_on_rising,
            "changes_on_falling_edge": changes_on_falling,
            "changes_on_both_clock_phases": both_phases,
            "full_cycle_apparent_period": fc_p,
            "half_cycle_period": hc_p,
            "clock_cycle_period": None,
            "is_fractional": False,
        }
        if hc_p is not None:
            steady_tail = hc[hc_start:]
            cyc_seg = steady_tail[:hc_p]
            hi_hc = cyc_seg.count("1")
            lo_hc = cyc_seg.count("0")
            rising_pos = [
                idx for idx in range(1, len(steady_tail))
                if steady_tail[idx - 1] == "0" and steady_tail[idx] == "1"
            ]
            # Wrap-around rising edge count within one period
            re_per_period = sum(1 for j in range(hc_p) if cyc_seg[j - 1] == "0" and cyc_seg[j] == "1")
            intervals_hc = [rising_pos[i + 1] - rising_pos[i] for i in range(len(rising_pos) - 1)]
            uniq_iv = sorted(set(intervals_hc))
            is_uniform = bool(len(intervals_hc) >= 1 and len(uniq_iv) == 1)
            clk_p: int | float = (hc_p // 2) if (hc_p % 2 == 0) else (hc_p / 2.0)
            avg_div: int | float | None = None
            if re_per_period >= 1:
                raw_avg = hc_p / (2.0 * re_per_period)
                avg_div = int(raw_avg) if float(raw_avg).is_integer() else round(raw_avg, 6)
            unif_div: int | float | None = None
            if is_uniform:
                iv0 = uniq_iv[0]
                unif_div = (iv0 // 2) if (iv0 % 2 == 0) else (iv0 / 2.0)
            entry.update({
                "steady_start_half_cycle": hc_start,
                "clock_cycle_period": clk_p,
                "is_fractional": bool(hc_p % 2 == 1),
                "high_half_cycles": hi_hc,
                "low_half_cycles": lo_hc,
                "duty_cycle": round(hi_hc / hc_p, 4),
                "rising_edges_per_period": re_per_period,
                "rising_edge_intervals_hc": intervals_hc[:12],
                "rising_edge_intervals_cycles": [
                    (iv // 2) if (iv % 2 == 0) else (iv / 2.0) for iv in intervals_hc[:12]
                ],
                "is_uniform_rising_edges": is_uniform,
                "uniform_divisor": unif_div,
                "average_divisor": avg_div,
            })
            if fc_p != clk_p:
                fc_desc = f"周期 {fc_p}" if fc_p is not None else "恒定或非周期"
                entry["aliasing_warning"] = (
                    f"输出 '{nm}' 在半周期精度下主周期为 {clk_p} 个时钟周期（{hc_p} 半周期），"
                    f"仅按全周期单相采样会混叠为{fc_desc}；验证分数分频或双沿输出请使用 freq_div 断言或 output_sequence(resolution='half_cycle')"
                )
        out[nm] = entry
    return out


def _comb_fanin_sources(cn: _CompiledNetlist, start_net: str) -> tuple[set[str], set[tuple[str, str]], int]:
    """Trace combinational fanin cone backwards from start_net.

    Returns (primary_input_nets, seq_output_pins={(cid, pin)}, comb_gate_count).
    """
    prim_nets: set[str] = set()
    seq_pins: set[tuple[str, str]] = set()
    comb_gates: set[str] = set()
    if not start_net or start_net in ("VCC", "GND"):
        return prim_nets, seq_pins, 0
    seen = {start_net}
    q = deque([start_net])
    in_names = {str(i["name"]) for i in (cn.netlist.get("inputs") or []) if isinstance(i, dict) and i.get("name")}
    while q:
        nm = q.popleft()
        for nd in cn.net_nodes.get(nm, []):
            if "." not in nd:
                if nd in in_names:
                    prim_nets.add(nm)
                continue
            cid, pname = nd.split(".", 1)
            comp = cn.comps.get(cid)
            chip = cn.comp_chips.get(cid)
            if not comp or not chip:
                continue
            pinfo = resolve_pin(comp, pname)
            if not pinfo or pinfo.get("dir") not in ("out", "inout"):
                continue
            cname = chip["name"]
            if cname in SEQ_CHIPS:
                seq_pins.add((cid, str(pinfo.get("canon_name") or pname)))
                continue
            if cname in ("RES", "SW"):
                upins = chip["units"].get(comp["unit"], {})
                for ip in upins:
                    if ip.upper() == pname.upper():
                        continue
                    inet = cn.get_pin_net(cid, ip)
                    if inet and inet not in ("VCC", "GND") and inet not in seen:
                        seen.add(inet)
                        q.append(inet)
                continue
            comb_gates.add(cid)
            upins = chip["units"].get(comp["unit"], {})
            for ip, info in upins.items():
                if ip.upper() == pname.upper() or info.get("dir") not in ("in", "inout"):
                    continue
                inet = cn.get_pin_net(cid, ip)
                if inet and inet not in ("VCC", "GND") and inet not in seen:
                    seen.add(inet)
                    q.append(inet)
    return prim_nets, seq_pins, len(comb_gates)


def _detect_glitch_hazards(
    cn: _CompiledNetlist,
    clock_names: list[str],
    output_names: list[str],
) -> list[dict[str, Any]]:
    """Statically detect combinational clock-gating and multi-bit async-decode glitch hazards."""
    hazards: list[dict[str, Any]] = []
    clk_nets = {cn.node_to_net.get(ck, ck): ck for ck in clock_names}

    # Map each sequential chip to whether its CLK depends on a primary clock
    seq_primary_clks: dict[str, set[str]] = {}
    for cid, chip in cn.comp_chips.items():
        if chip["name"] not in EDGE_SEQ_CHIPS:
            continue
        cnet = cn.get_pin_net(cid, "CLK")
        if not cnet:
            continue
        if cnet in clk_nets:
            seq_primary_clks[cid] = {cnet}
        else:
            p_ins, _, _ = _comb_fanin_sources(cn, cnet)
            matched_cks = p_ins & set(clk_nets.keys())
            if matched_cks:
                seq_primary_clks[cid] = matched_cks

    # 1. Combinational clock-gating hazard on outputs (mixes CLK + register driven by same CLK)
    out_to_net = {o["name"]: o["net"] for o in cn.outputs}
    for out_nm in output_names:
        onet = out_to_net.get(out_nm)
        if not onet or onet in ("VCC", "GND"):
            continue
        p_ins, s_pins, gate_cnt = _comb_fanin_sources(cn, onet)
        if gate_cnt == 0 or not s_pins:
            continue
        shared_cks = p_ins & set(clk_nets.keys())
        if not shared_cks:
            continue
        coupled_regs = sorted({cid for cid, _ in s_pins if seq_primary_clks.get(cid, set()) & shared_cks})
        if coupled_regs:
            ck_lbls = sorted(clk_nets[n] for n in shared_cks)
            hazards.append({
                "code": "CLOCK_GATING_GLITCH_RISK",
                "signal": out_nm,
                "net": onet,
                "clocks": ck_lbls,
                "registers": coupled_regs,
                "message": (
                    f"组合时钟门控毛刺风险：输出 '{out_nm}' 的组合路径同时依赖时钟 {ck_lbls} 与其驱动的寄存器 {coupled_regs}，"
                    "真实 74HC 硬件因 t_cq > t_gate 在时钟沿可能产生毛刺（建议改用互补沿触发器重定时，或用 cross_verify=true 做事件延迟仿真核验）"
                ),
            })

    # 2. Multi-bit combinational decode driving async CLR_N / PRE_N / LOAD_N
    for cid, chip in cn.comp_chips.items():
        cname = chip["name"]
        if cname not in EDGE_SEQ_CHIPS:
            continue
        async_pins = ("CLR_N", "PRE_N") if cname == "74HC74" else (("CLR_N",) if cname in ("74HC161", "74HC194") else (("LOAD_N",) if cname == "74HC191" else ()))
        for ap in async_pins:
            anet = cn.get_pin_net(cid, ap)
            if not anet or anet in ("VCC", "GND"):
                continue
            _, s_pins, gate_cnt = _comb_fanin_sources(cn, anet)
            if gate_cnt > 0 and len(s_pins) >= 2:
                src_regs = sorted({sc for sc, _ in s_pins})
                hazards.append({
                    "code": "ASYNC_DECODE_GLITCH_RISK",
                    "target": f"{cid}.{ap}",
                    "net": anet,
                    "registers": src_regs,
                    "message": (
                        f"异步控制译码毛刺风险：{cid}.{ap} 由多位寄存器信号 ({len(s_pins)} 路，来自 {src_regs}) 经组合门译码驱动，"
                        "真实器件位翻转偏斜可能引发虚假异步清零/置数（74HC161 优先改用同步 LD_N）"
                    ),
                })
    return hazards


def _detect_async_cascade_directions(
    cn: _CompiledNetlist,
    run_states: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Observe actual count direction of edge-triggered ripple-cascaded 1-bit FF chains (e.g. 74HC74).

    P1-01 + P1-02:
      - Breaks continuity on unknown X/Z values (never stitches across unknown gaps!).
      - Requires >= 3 valid transitions and >= 3 distinct states before declaring sustained 'up'/'down'.
      - Inspects external outputs on Q vs Q_N to report external_observed_direction honestly.
    """
    ffs = sorted(cid for cid, ch in cn.comp_chips.items() if ch["name"] == "74HC74")
    if len(ffs) < 2 or len(run_states) < 4:
        return []
    out_nets_by_net: dict[str, list[str]] = defaultdict(list)
    for o in cn.outputs:
        onet = str(o.get("net") or o.get("name") or "").strip()
        onm = str(o.get("name") or "").strip()
        if onet and onm:
            out_nets_by_net[onet].append(onm)

    out: list[dict[str, Any]] = []
    for f0 in ffs:
        q0 = cn.get_pin_net(f0, "Q")
        qn0 = cn.get_pin_net(f0, "Q_N")
        for f1 in ffs:
            if f1 == f0:
                continue
            clk1 = cn.get_pin_net(f1, "CLK")
            if not clk1 or clk1 not in (q0, qn0):
                continue
            trig_pin = "Q" if clk1 == q0 else "Q_N"
            q1 = cn.get_pin_net(f1, "Q")
            qn1 = cn.get_pin_net(f1, "Q_N")

            # Collect contiguous binary segments without stitching across X/Z!
            segments: list[list[int]] = []
            cur_seg: list[int] = []
            has_unknown_gap = False
            for st in run_states[:min(len(run_states), 256)]:
                regs = st.get("regs") or {}
                b0 = str(regs.get(f0, ""))
                b1 = str(regs.get(f1, ""))
                if b0 in ("0", "1") and b1 in ("0", "1"):
                    cur_seg.append((int(b1) << 1) | int(b0))
                else:
                    if cur_seg:
                        segments.append(cur_seg)
                        cur_seg = []
                    has_unknown_gap = True
            if cur_seg:
                segments.append(cur_seg)
            if not segments:
                continue
            # Use the longest contiguous binary segment
            best_seg = max(segments, key=len)
            if len(best_seg) < 4:
                continue
            diffs = [(best_seg[i + 1] - best_seg[i]) % 4 for i in range(len(best_seg) - 1) if best_seg[i + 1] != best_seg[i]]
            distinct_vals = set(best_seg)
            if not diffs:
                direction = "stuck"
            elif len(diffs) < 3 or len(distinct_vals) < 3:
                direction = "insufficient_transitions"
            elif all(d == 1 for d in diffs):
                direction = "up"
            elif all(d == 3 for d in diffs):
                direction = "down"
            else:
                direction = "non_monotonic"

            # Check external output polarity binding (Q vs Q_N vs mixed/both)
            q_outs = (out_nets_by_net.get(q0 or "", []), out_nets_by_net.get(q1 or "", []))
            qn_outs = (out_nets_by_net.get(qn0 or "", []), out_nets_by_net.get(qn1 or "", []))
            has_both_q = bool(q_outs[0] and q_outs[1])
            has_both_qn = bool(qn_outs[0] and qn_outs[1])
            has_mixed_polarity = (
                (bool(q_outs[0]) and bool(qn_outs[1]) and not has_both_q and not has_both_qn)
                or (bool(qn_outs[0]) and bool(q_outs[1]) and not has_both_q and not has_both_qn)
            )
            inv_dir = "up" if direction == "down" else ("down" if direction == "up" else direction)
            if has_both_qn and not has_both_q:
                output_polarity = "Q_N"
                ext_dir = inv_dir
                ext_outs = [qn_outs[0][0], qn_outs[1][0]]
            elif has_both_q and not has_both_qn:
                output_polarity = "Q"
                ext_dir = direction
                ext_outs = [q_outs[0][0], q_outs[1][0]]
            elif has_both_q and has_both_qn:
                output_polarity = "both"
                ext_dir = "ambiguous_both"
                ext_outs = [q_outs[0][0], q_outs[1][0], qn_outs[0][0], qn_outs[1][0]]
            elif has_mixed_polarity:
                output_polarity = "mixed"
                ext_dir = "mixed"
                ext_outs = [
                    (q_outs[0] or qn_outs[0])[0],
                    (q_outs[1] or qn_outs[1])[0],
                ]
            else:
                output_polarity = "unobserved"
                ext_dir = direction
                ext_outs = []

            out.append({
                "lsb_reg": f0,
                "msb_reg": f1,
                "trigger_source": f"{f0}.{trig_pin}",
                "observed_direction": direction,
                "q_direction": direction,
                "qn_direction": inv_dir,
                "external_observed_direction": ext_dir,
                "output_polarity": output_polarity,
                "external_outputs": ext_outs,
                "valid_transitions": len(diffs),
                "distinct_states": len(distinct_vals),
                "has_unknown_gap": has_unknown_gap,
                "sample_sequence": [f"{v:02b}" for v in best_seg[:8]],
            })
    return out


def _detect_bistable_latch_coupling(cn: _CompiledNetlist) -> list[dict[str, Any]]:
    """Flag cross-coupled 2-input NAND/NOR latches whose two control inputs are tied or not independent."""
    gates = [cid for cid, ch in cn.comp_chips.items() if ch["name"] in ("74HC00", "74HC01", "74HC03")]
    findings: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for i in range(len(gates)):
        for j in range(i + 1, len(gates)):
            g1, g2 = gates[i], gates[j]
            y1 = cn.get_pin_net(g1, "Y")
            y2 = cn.get_pin_net(g2, "Y")
            if not y1 or not y2 or y1 == y2:
                continue
            g1_in = [(p, cn.get_pin_net(g1, p)) for p in ("A", "B")]
            g2_in = [(p, cn.get_pin_net(g2, p)) for p in ("A", "B")]
            fb1 = [p for p, nm in g1_in if nm == y2]
            fb2 = [p for p, nm in g2_in if nm == y1]
            if not (fb1 and fb2):
                continue
            pk = (min(g1, g2), max(g1, g2))
            if pk in seen_pairs:
                continue
            seen_pairs.add(pk)
            ext1 = next((nm for p, nm in g1_in if p != fb1[0]), None) or ""
            ext2 = next((nm for p, nm in g2_in if p != fb2[0]), None) or ""
            if ext1 in ("VCC", "GND") or ext2 in ("VCC", "GND"):
                findings.append({
                    "code": "BISTABLE_LATCH_INPUT_COUPLING",
                    "gates": [g1, g2],
                    "inputs": [ext1, ext2],
                    "message": f"双稳态锁存环路 ({g1}/{g2}) 一侧控制端接死电源轨 ({ext1}, {ext2})，无法独立置位/复位与保持",
                })
                continue
            p1, _, _ = _comb_fanin_sources(cn, ext1)
            p2, _, _ = _comb_fanin_sources(cn, ext2)
            # Only flag when both inputs depend exclusively on the exact same single primary input
            if p1 and p1 == p2 and len(p1) == 1:
                only_in = next(iter(p1))
                findings.append({
                    "code": "BISTABLE_LATCH_INPUT_COUPLING",
                    "gates": [g1, g2],
                    "inputs": [ext1, ext2],
                    "shared_input": only_in,
                    "message": f"双稳态锁存环路 ({g1}/{g2}) 两侧控制端共源指向同一单输入 '{only_in}'，无法独立表示双触点悬空保持与消抖激励",
                })
    return findings


def verify_rs_debounce_latch(netlist: dict[str, Any]) -> dict[str, Any]:
    """Deterministically verify a cross-coupled 2-input NAND RS debounce latch via Set/Hold/Bounce/Reset/Hold/Bounce."""
    try:
        norm = normalize_netlist(netlist)
        cn = _CompiledNetlist(norm)
    except Exception as exc:
        return {"verified": False, "reason": f"compile_error: {exc}"}

    gates = [cid for cid, ch in cn.comp_chips.items() if ch["name"] in ("74HC00", "74HC01", "74HC03")]
    if len(gates) < 2:
        return {"verified": False, "reason": "no_nand_gates"}

    primary_in_names = {str(inp.get("name") or "") for inp in (cn.netlist.get("inputs") or []) if inp.get("name")}
    out_by_net: dict[str, list[str]] = defaultdict(list)
    for o in (cn.netlist.get("outputs") or []):
        if isinstance(o, dict) and o.get("name"):
            onm = str(o["name"])
            onet = str(o.get("net") or onm)
            out_by_net[onet].append(onm)

    seen_pairs: set[tuple[str, str]] = set()
    for i in range(len(gates)):
        for j in range(i + 1, len(gates)):
            g1, g2 = gates[i], gates[j]
            y1 = cn.get_pin_net(g1, "Y")
            y2 = cn.get_pin_net(g2, "Y")
            if not y1 or not y2 or y1 == y2:
                continue
            g1_in = [(p, cn.get_pin_net(g1, p)) for p in ("A", "B")]
            g2_in = [(p, cn.get_pin_net(g2, p)) for p in ("A", "B")]
            fb1 = [p for p, nm in g1_in if nm == y2]
            fb2 = [p for p, nm in g2_in if nm == y1]
            if not (fb1 and fb2):
                continue
            pk = (min(g1, g2), max(g1, g2))
            if pk in seen_pairs:
                continue
            seen_pairs.add(pk)
            ext1 = next((nm for p, nm in g1_in if p != fb1[0]), None) or ""
            ext2 = next((nm for p, nm in g2_in if p != fb2[0]), None) or ""
            if ext1 in ("VCC", "GND") or ext2 in ("VCC", "GND"):
                continue
            p1, _, _ = _comb_fanin_sources(cn, ext1)
            p2, _, _ = _comb_fanin_sources(cn, ext2)
            # Require two distinct independent primary control inputs (direct or through single-input inverters)
            if len(p1) != 1 or len(p2) != 1:
                continue
            in1 = next(iter(p1))
            in2 = next(iter(p2))
            if in1 == in2 or in1 not in primary_in_names or in2 not in primary_in_names:
                continue
            # Require at least one latch output to be observable via declared outputs (directly or via fanout)
            bound_outs = list(out_by_net.get(y1, [])) + list(out_by_net.get(y2, []))
            if not bound_outs:
                # Check if any declared output is combinational fanout of y1 or y2
                for onet, onames in out_by_net.items():
                    ps_o, _, _ = _comb_fanin_sources(cn, onet)
                    if in1 in ps_o and in2 in ps_o:
                        bound_outs.extend(onames)
            if not bound_outs:
                continue

            base_in = {
                str(inp["name"]): _to_logic(inp.get("default", 1))
                for inp in (cn.netlist.get("inputs") or [])
                if inp.get("name")
            }

            def _try_polarity(act_lvl: int) -> bool:
                idle_lvl = 1 - act_lvl
                sim = _Simulator(cn)

                def _step(v1: int, v2: int) -> tuple[bool, int | str, int | str]:
                    iv = dict(base_in)
                    iv[in1] = v1
                    iv[in2] = v2
                    ok_s = sim.settle(iv)
                    return ok_s, sim.net_val.get(y1, "X"), sim.net_val.get(y2, "X")

                # 1. Set (in1 active, in2 idle)
                ok1, s1_a, s1_b = _step(act_lvl, idle_lvl)
                if not ok1 or s1_a not in (0, 1) or s1_b not in (0, 1) or s1_a == s1_b:
                    return False
                # 2. Hold + repeated bounce on in1 (must hold steady!)
                for bv1, bv2 in (
                    (idle_lvl, idle_lvl),
                    (act_lvl, idle_lvl),
                    (idle_lvl, idle_lvl),
                    (act_lvl, idle_lvl),
                    (idle_lvl, idle_lvl),
                ):
                    okh, ha, hb = _step(bv1, bv2)
                    if not okh or (ha, hb) != (s1_a, s1_b):
                        return False
                # 3. Reset (in1 idle, in2 active) -> complementary state
                ok2, s2_a, s2_b = _step(idle_lvl, act_lvl)
                if not ok2 or (s2_a, s2_b) != (s1_b, s1_a):
                    return False
                # 4. Hold + repeated bounce on in2 (must hold steady!)
                for bv1, bv2 in (
                    (idle_lvl, idle_lvl),
                    (idle_lvl, act_lvl),
                    (idle_lvl, idle_lvl),
                    (idle_lvl, act_lvl),
                    (idle_lvl, idle_lvl),
                ):
                    okh2, ha2, hb2 = _step(bv1, bv2)
                    if not okh2 or (ha2, hb2) != (s2_a, s2_b):
                        return False
                return True

            if _try_polarity(0) or _try_polarity(1):
                return {
                    "verified": True,
                    "gates": [g1, g2],
                    "inputs": [in1, in2],
                    "outputs": bound_outs[:4],
                }
    return {"verified": False, "reason": "no_verified_rs_debounce_latch"}


def _detect_shift_group_direction(
    fc_seqs: dict[str, str],
) -> list[dict[str, Any]]:
    """Detect shift direction for numbered multi-bit output groups (e.g. L0..L3, LED1..LED4)."""
    groups: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for nm in fc_seqs:
        m = re.fullmatch(r"([A-Za-z_]+?)(\d+)", str(nm).strip())
        if m:
            groups[m.group(1).upper()].append((int(m.group(2)), nm))
    findings: list[dict[str, Any]] = []
    for prefix, items in sorted(groups.items()):
        if len(items) < 3 or len(items) > 16:
            continue
        items.sort(key=lambda x: x[0])
        names = [nm for _, nm in items]
        seqs = [str(fc_seqs.get(nm) or "").upper() for nm in names]
        min_len = min((len(s) for s in seqs), default=0)
        if min_len < 4:
            continue
        k = len(names)
        vecs = [tuple(seqs[j][t] for j in range(k)) for t in range(min_len)]
        if any(any(ch not in "01" for ch in v) for v in vecs):
            continue
        # Check whether there is a unique '1' (one-hot) or unique '0' (one-cold) per tick
        for marker, label in (("1", "single_high"), ("0", "single_low")):
            if all(v.count(marker) == 1 for v in vecs):
                pos = [v.index(marker) for v in vecs]
                steps = [(pos[i + 1] - pos[i]) % k for i in range(len(pos) - 1)]
                if all(s == 0 for s in steps):
                    sdir = "stationary"
                elif all(s == 1 for s in steps):
                    sdir = "increasing_index_right"
                elif all(s == (k - 1) for s in steps):
                    sdir = "decreasing_index_left"
                else:
                    sdir = "irregular"
                findings.append({
                    "group": prefix,
                    "outputs_in_order": names,
                    "pattern_kind": label,
                    "observed_shift_direction": sdir,
                    "positions_sample": pos[:8],
                })
                break
    return findings


def simulate_netlist(
    netlist: dict[str, Any],
    mode: str = "auto",
    vectors: list[dict[str, int]] | None = None,
    cycles: int = 16,
    reset_cycles: int = 1,
    check_self_start: bool = False,
    vector_layout: str = "auto",
    vectors_include_reset: bool | None = None,
) -> dict[str, Any]:
    """Run ERC + topological/SCC 4-value digital simulation on a netlist.

    Returns dict with keys:
      ok, converged, unconverged_nets, mode, erc, inputs, outputs,
      truth_table, states, sequences, state_sequence, waveform,
      cycle_info, self_start
    """
    cn = _CompiledNetlist(netlist)
    erc = check_erc(netlist)
    sim_mode = _detect_mode(cn, mode)
    input_names = [inp["name"] for inp in cn.netlist["inputs"]]
    output_names = [out["name"] for out in cn.outputs]

    base_result: dict[str, Any] = {
        "ok": erc["ok"],
        "converged": True,
        "unconverged_nets": [],
        "mode": sim_mode,
        "erc": erc,
        "inputs": input_names,
        "outputs": output_names,
        "truth_table": [],
        "states": [],
        "sequences": {nm: "" for nm in output_names},
        "state_sequence": [],
        "waveform": {},
        "cycle_info": {"period": None, "main_cycle": [], "reset_cycles": reset_cycles, "cycles": cycles},
        "self_start": None,
    }

    if not erc["ok"]:
        return base_result

    # Reject unsupported custom pinout-only chips honestly (never fabricate simulation pass!)
    unsupported: list[str] = []
    for cid, chip in cn.comp_chips.items():
        cname = chip["name"]
        if cname not in BUILTIN_SIM_CHIPS and not chip.get("truth_table"):
            if cname not in unsupported:
                unsupported.append(cname)
    if unsupported:
        base_result["ok"] = False
        base_result["code"] = "SIM_UNSUPPORTED_CHIP"
        base_result["unsupported_chips"] = unsupported
        base_result["simulated"] = False
        base_result["summary"] = (
            f"自定义器件 {', '.join(unsupported)} 仅含引脚定义（未配置声明式真值表），"
            "已完成 ERC 电气校验，但无法执行逻辑仿真。"
        )
        return base_result

    sim = _Simulator(cn)

    # P0-02: Run structural bistable latch coupling check BEFORE combinational/sequential split
    # so pure-gate RS debounce circuits NEVER bypass structural latch diagnostics!
    bistable_checks = _detect_bistable_latch_coupling(cn)
    if bistable_checks:
        if not isinstance(base_result.get("event_diagnostics"), dict):
            base_result["event_diagnostics"] = {}
        base_result["event_diagnostics"]["bistable_latch_checks"] = bistable_checks

    # -------------------- Combinational Mode --------------------
    if sim_mode == "combinational":
        if vectors is not None:
            vec_list = list(vectors)
        elif len(input_names) <= 6:
            vec_list = [
                dict(zip(input_names, bits))
                for bits in itertools.product((0, 1), repeat=len(input_names))
            ]
        else:
            vec_list = [
                dict(zip(input_names, bits))
                for bits in itertools.islice(itertools.product((0, 1), repeat=len(input_names)), 64)
            ]
            erc["warnings"].append(
                f"组合逻辑输入共 {len(input_names)} 位 (>6)，已自动截取前 64 行真值表；如需指定请传入 vectors"
            )

        wf: dict[str, list[int | str]] = {nm: [] for nm in input_names + output_names}
        tt: list[dict[str, Any]] = []
        comb_obs: list[dict[str, Any]] = []
        unconv: set[str] = set()
        for vec in vec_list:
            in_vals = {
                inp["name"]: _to_logic(vec.get(inp["name"], inp["default"]))
                for inp in cn.netlist["inputs"]
            }
            if not sim.settle(in_vals):
                unconv.update(sim.unconverged_nets)
            out_vals = sim.read_outputs()
            tt.append({"inputs": in_vals, "outputs": out_vals})
            if sim._has_observables:
                comb_obs.append(sim.read_observables())
            for nm in input_names:
                wf[nm].append(in_vals[nm])
            for nm in output_names:
                wf[nm].append(out_vals[nm])
                base_result["sequences"][nm] += str(out_vals[nm])

        if unconv:
            u_list = sorted(unconv)
            base_result["converged"] = False
            base_result["unconverged_nets"] = u_list
            base_result["ok"] = False
            erc["ok"] = False
            erc["errors"].append(
                f"组合逻辑未收敛（可能存在振荡环路，如奇数级反相器闭环）: {', '.join(u_list[:12])}"
            )

        base_result["truth_table"] = tt
        base_result["waveform"] = wf
        if sim._has_observables:
            obs_summary = _summarize_observables(comb_obs, cn)
            if obs_summary is not None:
                base_result["observables"] = obs_summary
        return base_result

    # -------------------- Sequential Mode --------------------
    clock_names = [inp["name"] for inp in cn.netlist["inputs"] if inp["kind"] == "clock"]
    reset_n_names = [inp["name"] for inp in cn.netlist["inputs"] if inp["kind"] == "reset_n"]
    reset_p_names = [inp["name"] for inp in cn.netlist["inputs"] if inp["kind"] == "reset"]

    default_in: dict[str, int] = {
        inp["name"]: int(inp["default"]) for inp in cn.netlist["inputs"]
    }
    for rn in reset_n_names:
        default_in[rn] = 1
    for rp in reset_p_names:
        default_in[rp] = 0
    for ck in clock_names:
        default_in[ck] = 0

    wf_signals = list(input_names) + list(output_names)
    wf_seq: dict[str, list[int | str]] = {nm: [] for nm in wf_signals}
    states: list[dict[str, Any]] = []
    traces = {name: [] for name in cn.net_nodes}
    hc_seqs: dict[str, str] = {nm: "" for nm in output_names}
    hc_traces: dict[str, list[str]] = {name: [] for name in cn.net_nodes}
    has_auto_clock_half_cycles = False

    def capture_nets(values):
        for name, samples in traces.items():
            samples.append(str(values.get(name, "X")))

    def capture_hc_nets(values):
        for name, samples in hc_traces.items():
            samples.append(str(values.get(name, "X")))

    run_state_seq: list[str] = []
    run_obs_samples: list[dict[str, Any]] = []
    unconv_seq: set[str] = set()
    closing_state: str | None = None
    closing_sample: dict[str, Any] | None = None

    # 1. Reset phase
    rc = max(0, int(reset_cycles))
    total_cycles = max(1, int(cycles))
    vl_norm = str(vector_layout or "auto").strip().lower()
    if vl_norm == "auto" and isinstance(vectors_include_reset, bool):
        vl_norm = "reset_and_run" if vectors_include_reset else "run_only"
    if vl_norm == "run_only":
        vectors_include_reset = False
    elif vl_norm == "reset_and_run":
        vectors_include_reset = vectors is not None
    else:
        vectors_include_reset = bool(vectors and rc > 0 and len(vectors) >= rc + total_cycles)
    for cyc in range(rc):
        rst_in: dict[str, int | str] = dict(default_in)
        if vectors_include_reset and vectors and cyc < len(vectors):
            for k, v in vectors[cyc].items():
                if k in rst_in:
                    rst_in[k] = _to_logic(v)
        for rn in reset_n_names:
            rst_in[rn] = 0
        for rp in reset_p_names:
            rst_in[rp] = 1
        for ck in clock_names:
            rst_in[ck] = 0
        if not sim.settle(rst_in):
            unconv_seq.update(sim.unconverged_nets)
        sim._capture_clk_levels()
        out_low = sim.read_outputs()
        regs = sim.get_state_bits_map()
        sbits = "".join(regs.values())
        capture_nets(sim.net_val)
        states.append({
            "cycle": cyc,
            "phase": "reset",
            "inputs": rst_in,
            "outputs": out_low,
            "regs": regs,
            "state_bits": sbits,
        })
        for nm in input_names:
            wf_seq[nm].extend([rst_in[nm], rst_in[nm]])
        for nm in output_names:
            wf_seq[nm].extend([out_low[nm], out_low[nm]])

    # Initialize run-phase base with the first run vector's non-clock inputs (regardless of rc)
    # so cycle 0 never suffers a stale-input settle glitch before step_clock() or explicit edges.
    run_base: dict[str, int | str] = dict(default_in)
    if vectors:
        first_run_idx = rc if vectors_include_reset else 0
        if first_run_idx < len(vectors):
            for k, v in vectors[first_run_idx].items():
                if k in run_base and k not in clock_names:
                    run_base[k] = _to_logic(v)
    if not sim.settle(run_base):
        unconv_seq.update(sim.unconverged_nets)
    sim._capture_clk_levels()
    init_out = sim.read_outputs()
    init_regs = sim.get_state_bits_map()
    init_obs = sim.read_observables() if sim._has_observables else None
    initial_sample: dict[str, Any] = {
        "cycle": rc,
        "phase": "initial",
        "inputs": dict(run_base),
        "outputs": init_out,
        "regs": init_regs,
        "state_bits": "".join(init_regs.values()),
    }
    if init_obs is not None:
        initial_sample["observables"] = {
            "displays": {k: v["symbol"] for k, v in init_obs["displays"].items()},
            "leds": dict(init_obs["leds"]),
        }
    sim._reset_event_counters()
    sim.track_events = True

    non_ctrl_inputs = [
        inp["name"] for inp in cn.netlist["inputs"] if inp["kind"] == "signal"
    ]
    seen_non_ctrl: dict[str, set[int | str]] = {nm: set() for nm in non_ctrl_inputs}
    reset_all_names = list(reset_n_names) + list(reset_p_names)
    seen_reset_inputs: dict[str, set[int | str]] = {nm: set() for nm in reset_all_names}
    has_explicit_clock = False

    for i in range(total_cycles):
        cyc_in: dict[str, int | str] = dict(default_in)
        vec_idx = (rc + i) if vectors_include_reset else i
        if vectors and vec_idx < len(vectors):
            for k, v in vectors[vec_idx].items():
                if k in cyc_in:
                    cyc_in[k] = _to_logic(v)
        for nm in non_ctrl_inputs:
            seen_non_ctrl[nm].add(cyc_in[nm])
        for nm in reset_all_names:
            seen_reset_inputs[nm].add(cyc_in[nm])

        if clock_names:
            if vectors and vec_idx < len(vectors) and any(ck in vectors[vec_idx] for ck in clock_names):
                has_explicit_clock = True
                sim.apply_explicit_step(cyc_in, clock_names)
                if sim.ever_unconverged:
                    unconv_seq.update(sim.all_unconverged_nets)
                if not sim.converged:
                    unconv_seq.update(sim.unconverged_nets)
                out_post = sim.read_outputs()
                regs_post = sim.get_state_bits_map()
                sbits_post = "".join(regs_post.values())
                obs_post = sim.read_observables() if sim._has_observables else None
                st_rec = {
                    "cycle": rc + i,
                    "phase": "run",
                    "inputs": dict(cyc_in),
                    "outputs": out_post,
                    "regs": regs_post,
                    "state_bits": sbits_post,
                }
                if obs_post is not None:
                    run_obs_samples.append(obs_post)
                    st_rec["observables"] = {
                        "displays": {k: v["symbol"] for k, v in obs_post["displays"].items()},
                        "leds": dict(obs_post["leds"]),
                    }
                capture_nets(sim.net_val)
                states.append(st_rec)
                run_state_seq.append(sbits_post)
                for nm in output_names:
                    base_result["sequences"][nm] += str(out_post[nm])
                for nm in input_names:
                    wf_seq[nm].append(cyc_in[nm])
                for nm in output_names:
                    wf_seq[nm].append(out_post[nm])
            else:
                out_hi, regs_hi, out_lo, regs_lo = sim.step_clock(cyc_in, clock_names)
                if sim.ever_unconverged:
                    unconv_seq.update(sim.all_unconverged_nets)

                # Authentic per-cycle pre-edge sample settled under cyc_in (CLK=0):
                # guarantees inputs, regs, outputs, and observables in st_rec are 100% mutually consistent
                # and strictly aligned 1-to-1 with vectors[vec_idx] for every cycle i=0..total_cycles-1!
                pre_out = sim._last_pre_out if isinstance(getattr(sim, "_last_pre_out", None), dict) else out_lo
                pre_regs = sim._last_pre_regs if isinstance(getattr(sim, "_last_pre_regs", None), dict) else regs_lo
                pre_obs = getattr(sim, "_last_pre_obs", None)
                sbits_pre = "".join(pre_regs.values())

                in_hi = dict(cyc_in)
                in_lo = dict(cyc_in)
                for ck in clock_names:
                    in_hi[ck] = 1
                    in_lo[ck] = 0

                st_rec = {
                    "cycle": rc + i,
                    "phase": "run",
                    "inputs": dict(in_lo),
                    "outputs": pre_out,
                    "regs": pre_regs,
                    "state_bits": sbits_pre,
                }
                if pre_obs is not None:
                    run_obs_samples.append(pre_obs)
                    st_rec["observables"] = {
                        "displays": {k: v["symbol"] for k, v in pre_obs["displays"].items()},
                        "leds": dict(pre_obs["leds"]),
                    }
                capture_nets(sim._last_pre_nets)
                has_auto_clock_half_cycles = True
                capture_hc_nets(sim._last_pre_nets)
                capture_hc_nets(getattr(sim, "_last_high_nets", sim._last_pre_nets))
                states.append(st_rec)
                run_state_seq.append(sbits_pre)
                for nm in output_names:
                    base_result["sequences"][nm] += str(pre_out[nm])
                    hc_seqs[nm] += f"{pre_out[nm]}{out_hi[nm]}"
                if i == total_cycles - 1:
                    # Capture closing post-clock state for exact period detection & final transition coverage!
                    closing_state = "".join(regs_lo.values())
                    closing_obs = sim.read_observables() if sim._has_observables else None
                    closing_sample = {
                        "cycle": rc + total_cycles,
                        "phase": "closing",
                        "inputs": dict(in_lo),
                        "outputs": out_lo,
                        "regs": regs_lo,
                        "state_bits": closing_state,
                    }
                    if closing_obs is not None:
                        closing_sample["observables"] = {
                            "displays": {k: v["symbol"] for k, v in closing_obs["displays"].items()},
                            "leds": dict(closing_obs["leds"]),
                        }

                for nm in input_names:
                    wf_seq[nm].extend([in_lo[nm], in_hi[nm]])
                for nm in output_names:
                    wf_seq[nm].extend([pre_out[nm], out_hi[nm]])
        else:
            if not sim.settle(cyc_in):
                unconv_seq.update(sim.unconverged_nets)
            sim._sample_async_phase_events()
            out_post = sim.read_outputs()
            regs_post = sim.get_state_bits_map()
            sbits_post = "".join(regs_post.values())
            obs_post = sim.read_observables() if sim._has_observables else None
            st_nc = {
                "cycle": rc + i,
                "phase": "run",
                "inputs": dict(cyc_in),
                "outputs": out_post,
                "regs": regs_post,
                "state_bits": sbits_post,
            }
            if obs_post is not None:
                run_obs_samples.append(obs_post)
                st_nc["observables"] = {
                    "displays": {k: v["symbol"] for k, v in obs_post["displays"].items()},
                    "leds": dict(obs_post["leds"]),
                }
            capture_nets(sim.net_val)
            states.append(st_nc)
            run_state_seq.append(sbits_post)
            for nm in output_names:
                base_result["sequences"][nm] += str(out_post[nm])
            for nm in input_names:
                wf_seq[nm].append(cyc_in[nm])
            for nm in output_names:
                wf_seq[nm].append(out_post[nm])

    sim.track_events = False
    if sim.ever_unconverged:
        unconv_seq.update(sim.all_unconverged_nets)
    if sim.ripple_error:
        base_result["converged"] = False
        base_result["ok"] = False
        erc["ok"] = False
        erc["errors"].append(sim.ripple_error)
    if unconv_seq:
        u_list = sorted(unconv_seq)
        base_result["converged"] = False
        base_result["unconverged_nets"] = u_list
        base_result["ok"] = False
        erc["ok"] = False
        erc["errors"].append(f"时序电路组合子网未收敛（可能存在门控振荡）: {', '.join(u_list[:12])}")

    state_ctrl_inputs = _state_control_inputs(cn, sim.state, non_ctrl_inputs)
    varying_inputs = [nm for nm, vals in seen_non_ctrl.items() if len(vals) > 1]
    varying_state_inputs = [nm for nm in state_ctrl_inputs if len(seen_non_ctrl.get(nm, set())) > 1]
    varying_reset_inputs = [nm for nm, vals in seen_reset_inputs.items() if len(vals) > 1]
    non_autonomous = bool(varying_state_inputs or varying_reset_inputs or has_explicit_clock)
    base_result["states"] = states
    base_result["net_traces"] = {name: "".join(samples) for name, samples in traces.items()}
    if has_auto_clock_half_cycles and not has_explicit_clock:
        base_result["half_cycle_sequences"] = hc_seqs
        base_result["half_cycle_net_traces"] = {name: "".join(samples) for name, samples in hc_traces.items()}
        if not non_autonomous and base_result["converged"]:
            base_result["output_period_metrics"] = _analyze_output_period_metrics(hc_seqs, base_result["sequences"])
    glitch_hazards = _detect_glitch_hazards(cn, clock_names, output_names)
    if glitch_hazards:
        base_result["glitch_hazards"] = glitch_hazards
    pin_map = {cid: {"_chip": cn.comp_chips[cid]["name"]} for cid in sim.state}
    for cid in pin_map:
        for pin in cn.comp_chips[cid]["units"][cn.comps[cid]["unit"]]:
            pin_map[cid][pin] = cn.get_pin_net(cid, pin) or "<UNCONNECTED>"
    base_result["reg_pin_map"] = pin_map
    base_result["initial_sample"] = initial_sample
    if closing_sample is not None:
        base_result["closing_sample"] = closing_sample
    if vectors is not None:
        run_vec_start = rc if vectors_include_reset else 0
        used_vec_end = min(len(vectors), run_vec_start + total_cycles)
        base_result["vector_layout_used"] = "reset_and_run" if vectors_include_reset else "run_only"
        base_result["run_vector_start"] = run_vec_start
        base_result["reset_vectors_consumed"] = min(rc, len(vectors)) if vectors_include_reset else 0
        base_result["unused_vector_count"] = max(0, len(vectors) - used_vec_end)
        available = max(0, len(vectors) - run_vec_start)
        missing = max(0, total_cycles - available)
        base_result["default_filled_run_ticks"] = missing
        if vl_norm == "reset_and_run" and rc > 0 and missing:
            base_result["vector_layout_warning"] = {
                "code": "VECTOR_LAYOUT_MISMATCH", "vector_layout_used": "reset_and_run",
                "supplied_vectors": len(vectors), "required_vectors": rc + total_cycles,
                "reset_cycles": rc, "run_cycles": total_cycles, "run_vector_start": run_vec_start,
                "run_vectors_available": available, "default_filled_run_ticks": missing,
                "has_hardware_reset_input": bool(reset_n_names or reset_p_names),
                "message": (f"reset_and_run 前 {rc} 拍用于复位，消耗 {min(rc, len(vectors))} 个向量；"
                            f"运行从下标 {run_vec_start} 开始，仅剩 {available}/{total_cycles} 个向量，末尾 {missing} 拍使用默认输入。"
                            "若全部向量均为运行拍，请改用 vector_layout='run_only' 或 'auto'。"),
            }
    base_result["state_sequence"] = run_state_seq
    base_result["waveform"] = wf_seq
    base_result["event_diagnostics"] = _build_causal_event_diagnostics(cn, sim.events)
    if bistable_checks:
        base_result["event_diagnostics"]["bistable_latch_checks"] = bistable_checks
    # P2-02: Honest reset evidence distinguishing reset port presence, reset_cycles executed, and actual pin connection!
    rst_port_nets = {cn.node_to_net.get(nm, nm) for nm in (list(reset_n_names) + list(reset_p_names))}
    regs_with_reset: list[str] = []
    regs_without_reset: list[str] = []
    for rcid in sorted(sim.state.keys()):
        rchip = cn.comp_chips[rcid]["name"]
        rpins = ("CLR_N", "PRE_N") if rchip == "74HC74" else (("CLR_N", "LD_N") if rchip == "74HC161" else (("LOAD_N",) if rchip == "74HC191" else ("CLR_N",)))
        wired_to_rst = False
        if rst_port_nets:
            for rp in rpins:
                rnet = cn.get_pin_net(rcid, rp)
                if rnet and (rnet in rst_port_nets or _cone_reaches_nets(cn, rnet, {n: n for n in rst_port_nets}) is not None):
                    wired_to_rst = True
                    break
        if wired_to_rst:
            regs_with_reset.append(rcid)
        else:
            regs_without_reset.append(rcid)
    reset_port_present = bool(reset_n_names or reset_p_names)
    reset_applied = bool(reset_port_present and rc > 0 and regs_with_reset and not regs_without_reset)
    base_result["reset_evidence"] = {
        "has_hardware_reset_input": reset_port_present,
        "reset_port_present": reset_port_present,
        "reset_inputs": list(reset_n_names) + list(reset_p_names),
        "reset_cycles": rc,
        "reset_cycles_executed": rc,
        "reset_applied": reset_applied,
        "registers_with_reset": regs_with_reset,
        "registers_without_reset": regs_without_reset,
        "initialized_by_simulator_zero": not reset_applied,
    }
    obs_summary = _summarize_observables(run_obs_samples, cn) if sim._has_observables else None
    if obs_summary is not None:
        base_result["observables"] = obs_summary
    run_only_states = [s for s in states if s.get("phase") == "run"]
    tsnaps = _build_transition_snapshots(
        run_only_states,
        obs_summary["display_sequence"] if isinstance(obs_summary, dict) else None,
        max_rows=18,
    )
    if tsnaps:
        base_result["transition_snapshots"] = tsnaps

    has_x_states = any(("X" in s or "Z" in s) for s in run_state_seq)
    if has_x_states:
        base_result["has_unknown_states"] = True
        if run_state_seq and all(("X" in s or "Z" in s) for s in run_state_seq) and not varying_state_inputs:
            # Permanently stuck in unknown 'X'/'Z' register state under fixed inputs -> NOT a clean pass!
            if not vectors:
                base_result["ok"] = False
                erc["warnings"].append("时序仿真寄存器全程处于未知态 (X/Z)，请检查异步控制端与初始化复位电路")

    if non_autonomous:
        inc_reason = (
            "non_uniform_clock_sampling"
            if has_explicit_clock
            else ("varying_reset_inputs" if varying_reset_inputs else "varying_inputs")
        )
        base_result["cycle_info"] = {
            "period": None,
            "main_cycle": [],
            "reset_cycles": rc,
            "cycles": total_cycles,
            "inconclusive_reason": inc_reason,
        }
        if check_self_start:
            ss_reason = (
                "包含显式时钟/混合时钟采样（non_uniform_clock_sampling），无法按均匀自治转移判定主循环与自启动"
                if has_explicit_clock
                else (
                    f"运行阶段复位信号动态变化（{', '.join(varying_reset_inputs)}），无法按自治电路判定主循环与自启动"
                    if varying_reset_inputs
                    else f"影响状态转移的外部输入随周期变化（非自治状态机: {', '.join(varying_state_inputs)}），无法仅按单一静态输入判定主循环与自启动"
                )
            )
            base_result["self_start"] = {
                "checked": False,
                "is_self_starting": None,
                "exhaustive": False,
                "states_checked": 0,
                "total_states": 0,
                "main_cycle": [],
                "converging_states": {},
                "trapped_states": {},
                "inconclusive_states": {},
                "summary": ss_reason,
            }
    else:
        probe_seq = list(run_state_seq) + ([closing_state] if closing_state is not None else [])
        period, main_cycle = _find_main_cycle(probe_seq)
        base_result["cycle_info"] = {
            "period": period,
            "main_cycle": main_cycle,
            "reset_cycles": rc,
            "cycles": total_cycles,
        }
        if check_self_start and clock_names and base_result["converged"]:
            base_result["self_start"] = _probe_self_start(cn, run_base, clock_names, main_cycle)
            base_result["self_start"]["fixed_controls"] = {name: run_base[name] for name in state_ctrl_inputs}
            base_result["self_start"]["reset_active"] = any(run_base[n] != default_in[n] for n in reset_all_names)

    _attach_cross_register_diagnostics(
        cn,
        sim.events,
        base_result["event_diagnostics"],
        run_only_states,
        (base_result.get("cycle_info") or {}).get("period"),
        has_varying_inputs=non_autonomous,
    )
    async_cascades = _detect_async_cascade_directions(cn, run_only_states)
    if async_cascades:
        base_result["event_diagnostics"]["async_cascades"] = async_cascades
    shift_checks = _detect_shift_group_direction(base_result["sequences"])
    if shift_checks:
        base_result["event_diagnostics"]["shift_pattern_checks"] = shift_checks

    return base_result


# ---------------------------------------------------------------------------
# Breadboard Wiring Exporter
# ---------------------------------------------------------------------------
def export_wiring(netlist: dict[str, Any]) -> dict[str, Any]:
    """Export physical breadboard BOM, pin-to-pin wiring table, and power notes.

    Refuses to emit a bogus BOM/wiring table when package/pin validation fails.
    Merges multi-unit components (e.g. U1A + U1B -> physical IC U1).
    Includes implicit Pin 2 -> VCC connection for PULLUP resistors.
    """
    erc = check_erc(netlist)
    if not erc["ok"]:
        return {
            "ok": False,
            "errors": list(erc["errors"]),
            "warnings": list(erc["warnings"]),
            "bom": [],
            "pin_connections": [],
            "power_notes": [],
        }
    cn = _CompiledNetlist(netlist)

    # 1. Build BOM merged by physical package designator
    pkg_map: dict[str, dict[str, Any]] = {}
    for cid, comp in cn.comps.items():
        chip = cn.comp_chips[cid]
        phys = cid if chip["category"] == "peripheral" else split_comp_id(cid)[0]
        if phys not in pkg_map:
            pkg_map[phys] = {
                "designator": phys,
                "chip": chip["name"],
                "category": chip["category"],
                "package_pins": chip["package_pins"],
                "vcc_pin": chip["vcc_pin"],
                "gnd_pin": chip["gnd_pin"],
                "units_used": [],
                "qty": 1,
                "value": comp["value"],
                "summary": chip["function_summary"],
            }
        pkg_map[phys]["units_used"].append(cid)
        if comp["value"] and not pkg_map[phys]["value"]:
            pkg_map[phys]["value"] = comp["value"]

    bom = [pkg_map[k] for k in sorted(pkg_map.keys())]

    # 2. Build net-by-net physical pin connection checklist (include single-node output nets & implicit IC/PULLUP supplies!)
    output_nets = {o["net"] for o in cn.outputs}
    pin_connections: list[dict[str, Any]] = []
    vcc_extra_entries: list[dict[str, Any]] = []
    gnd_extra_entries: list[dict[str, Any]] = []
    for item in bom:
        if item["category"] != "peripheral":
            if item.get("vcc_pin") is not None:
                vcc_extra_entries.append({
                    "node": f"{item['designator']}.VCC",
                    "designator": item["designator"],
                    "chip": item["chip"],
                    "pin": item["vcc_pin"],
                    "pin_name": "VCC",
                    "dir": "pwr",
                    "desc": "+5V芯片供电脚",
                })
            if item.get("gnd_pin") is not None:
                gnd_extra_entries.append({
                    "node": f"{item['designator']}.GND",
                    "designator": item["designator"],
                    "chip": item["chip"],
                    "pin": item["gnd_pin"],
                    "pin_name": "GND",
                    "dir": "gnd",
                    "desc": "芯片接地脚",
                })
    for cid, comp in cn.comps.items():
        if cn.comp_chips[cid]["name"] == "PULLUP":
            vcc_extra_entries.append({
                "node": f"{cid}.P2(VCC)",
                "designator": cid,
                "chip": "PULLUP",
                "pin": 2,
                "pin_name": "VCC",
                "dir": "pwr",
                "desc": "上拉电阻另一端接+5V(VCC)",
            })

    all_net_names = set(cn.net_nodes.keys())
    if vcc_extra_entries:
        all_net_names.add("VCC")
    if gnd_extra_entries:
        all_net_names.add("GND")

    for nname in sorted(all_net_names):
        nodes = cn.net_nodes.get(nname, [])
        if len(nodes) <= 1 and nname not in ("VCC", "GND") and nname not in output_nets:
            continue
        conns: list[dict[str, Any]] = []
        seen_phys_keys: set[tuple[str, int | None, str]] = set()
        is_pwr = nname in ("VCC", "GND")
        if is_pwr and not any(normalize_power_name(nd) == nname for nd in nodes):
            seen_phys_keys.add(("PWR", None, nname))
            conns.append({
                "node": nname,
                "designator": "PWR",
                "chip": nname,
                "pin": None,
                "pin_name": nname,
                "dir": "pwr" if nname == "VCC" else "gnd",
                "desc": "+5V电源轨" if nname == "VCC" else "GND地轨",
            })
        for nd in nodes:
            pwr = normalize_power_name(nd)
            if pwr is not None:
                pk = ("PWR", None, pwr)
                if pk in seen_phys_keys:
                    continue
                seen_phys_keys.add(pk)
                conns.append({
                    "node": pwr,
                    "designator": "PWR",
                    "chip": pwr,
                    "pin": None,
                    "pin_name": pwr,
                    "dir": "pwr" if pwr == "VCC" else "gnd",
                    "desc": "+5V电源轨" if pwr == "VCC" else "GND地轨",
                })
            elif nd in cn.inputs:
                pk = ("EXT", None, nd)
                if pk in seen_phys_keys:
                    continue
                seen_phys_keys.add(pk)
                inp = cn.inputs[nd]
                conns.append({
                    "node": nd,
                    "designator": "EXT",
                    "chip": "INPUT",
                    "pin": None,
                    "pin_name": nd,
                    "dir": "in",
                    "desc": f"外部输入 ({inp['kind']})",
                })
            elif "." in nd and nd in cn.pin_meta:
                cid = nd.split(".", 1)[0]
                meta = cn.pin_meta[nd]
                chip = cn.comp_chips[cid]
                phys = cid if chip["category"] == "peripheral" else split_comp_id(cid)[0]
                pk = (phys, meta["pin"], "" if meta["pin"] is not None else str(meta["pin_name"]))
                if pk in seen_phys_keys:
                    continue
                seen_phys_keys.add(pk)
                conns.append({
                    "node": nd,
                    "designator": phys,
                    "chip": chip["name"],
                    "pin": meta["pin"],
                    "pin_name": meta["pin_name"],
                    "dir": meta["dir"],
                    "desc": meta["desc"],
                })
        if nname == "VCC":
            for extra in vcc_extra_entries:
                pk = (extra["designator"], extra["pin"], "" if extra["pin"] is not None else str(extra["pin_name"]))
                if pk not in seen_phys_keys:
                    seen_phys_keys.add(pk)
                    conns.append(extra)
        elif nname == "GND":
            for extra in gnd_extra_entries:
                pk = (extra["designator"], extra["pin"], "" if extra["pin"] is not None else str(extra["pin_name"]))
                if pk not in seen_phys_keys:
                    seen_phys_keys.add(pk)
                    conns.append(extra)
        if conns:
            pin_connections.append({
                "net": nname,
                "is_power": is_pwr,
                "connections": conns,
            })

    # 2b. Build per-physical-IC pinout checklist (sorted by physical pin number) for breadboard wiring readability
    net_to_conns: dict[str, list[dict[str, Any]]] = {
        pc["net"]: pc["connections"] for pc in pin_connections
    }
    ic_pinouts: list[dict[str, Any]] = []
    for item in bom:
        phys = item["designator"]
        chip = get_chip(item["chip"])
        if not chip:
            continue
        pin_rows_by_num: dict[int, dict[str, Any]] = {}
        # Explicit power pins first for ICs
        vp = item.get("vcc_pin")
        gp = item.get("gnd_pin")
        if vp is not None:
            pin_rows_by_num[int(vp)] = {
                "pin": int(vp),
                "pin_name": "VCC",
                "unit": "",
                "dir": "pwr",
                "net": "VCC",
                "peers": ["+5V电源轨"],
            }
        if gp is not None:
            pin_rows_by_num[int(gp)] = {
                "pin": int(gp),
                "pin_name": "GND",
                "unit": "",
                "dir": "gnd",
                "net": "GND",
                "peers": ["GND地轨"],
            }
        # Explicit implicit Pin 2 -> VCC for PULLUP resistor so per-IC view shows both terminals!
        if item["chip"] == "PULLUP":
            pin_rows_by_num[2] = {
                "pin": 2,
                "pin_name": "VCC",
                "unit": "",
                "dir": "pwr",
                "net": "VCC",
                "peers": ["+5V电源轨"],
            }
        # Populate used unit pins
        for cid in item.get("units_used") or []:
            comp_obj = cn.comps.get(cid)
            if not comp_obj:
                continue
            unit_key = comp_obj["unit"]
            unit_pins = (chip.get("units") or {}).get(unit_key) or {}
            for pname, pmeta in unit_pins.items():
                pnum = pmeta.get("pin")
                if pnum is None:
                    continue
                net_nm = cn.get_pin_net(cid, pname)
                peers: list[str] = []
                if net_nm:
                    for c_peer in net_to_conns.get(net_nm, []):
                        if c_peer.get("designator") == phys and c_peer.get("pin") == pnum:
                            continue
                        if c_peer.get("designator") in ("PWR", "EXT"):
                            peers.append(str(c_peer.get("pin_name") or c_peer.get("node") or ""))
                        elif c_peer.get("pin") is not None:
                            peers.append(f"{c_peer['designator']}.Pin{c_peer['pin']}({c_peer['pin_name']})")
                        else:
                            peers.append(str(c_peer.get("node") or ""))
                pin_rows_by_num[int(pnum)] = {
                    "pin": int(pnum),
                    "pin_name": pname,
                    "unit": unit_key if len(chip.get("units") or {}) > 1 else "",
                    "dir": pmeta.get("dir", ""),
                    "net": net_nm or "（未接/悬空）",
                    "peers": peers[:8] + ([f"...共{len(peers)}处"] if len(peers) > 8 else []),
                }
        ic_pinouts.append({
            "designator": phys,
            "chip": item["chip"],
            "category": item["category"],
            "package_pins": item["package_pins"],
            "units_used": list(item.get("units_used") or []),
            "pins": [pin_rows_by_num[k] for k in sorted(pin_rows_by_num.keys())],
        })

    # 3. Power & decoupling notes for every physical IC
    power_notes: list[str] = []
    for item in bom:
        if item["category"] == "peripheral":
            continue
        vp = item["vcc_pin"]
        gp = item["gnd_pin"]
        if vp is not None and gp is not None:
            extra = ""
            if item["chip"] == "CD4007":
                extra = "【衬底铁律：14脚VDD必须接最高电位，7脚VSS必须接最低电位】"
            power_notes.append(
                f"{item['designator']} ({item['chip']}, DIP-{item['package_pins']}): "
                f"第{vp}脚接 +5V(VCC)，第{gp}脚接 GND，就近并联 0.1uF 陶瓷退耦电容。{extra}"
            )
    if power_notes:
        power_notes.append("检查所有未使用的CMOS门/触发器输入端(含多余PRE_N/CLR_N)，必须可靠接VCC或GND，严禁悬空！")

    return {
        "ok": True,
        "errors": [],
        "warnings": list(cn.warnings),
        "bom": bom,
        "pin_connections": pin_connections,
        "ic_pinouts": ic_pinouts,
        "power_notes": power_notes,
    }


def check_inventory(
    netlist: dict[str, Any],
    inventory_limits: dict[str, int | None] | None = None,
) -> dict[str, Any]:
    """Check physical package counts against per-chip inventory limits.

    Reuses _CompiledNetlist physical package grouping (U1A + U1B = 1 physical package).
    Returns {"ok": bool, "usage": {...}, "violations": [...]}.
    """
    cn = _CompiledNetlist(netlist)
    limits = inventory_limits if inventory_limits is not None else user_store.get_inventory_map(list_chips())
    limits_upper = {str(k).upper(): v for k, v in limits.items()}

    # Count physical packages and total logical units per chip model
    pkg_ids_by_chip: dict[str, list[str]] = defaultdict(list)
    units_used_by_chip: dict[str, int] = defaultdict(int)
    units_per_pkg_by_chip: dict[str, int] = {}

    for phys_id, pkg in cn.phys_packages.items():
        cname = pkg["chip"]
        pkg_ids_by_chip[cname].append(phys_id)
        units_used_by_chip[cname] += len(pkg["units"])
        ch = get_chip(cname)
        units_per_pkg_by_chip[cname] = max(1, len((ch or {}).get("units") or {"A": {}}))

    # Also track limited peripherals (e.g., SEG7_CC / SEG7_CA)
    for cid, comp in cn.comps.items():
        chip = cn.comp_chips[cid]
        if chip["category"] == "peripheral":
            cname = chip["name"]
            pkg_ids_by_chip[cname].append(cid)
            units_used_by_chip[cname] += 1
            units_per_pkg_by_chip[cname] = 1

    usage: dict[str, dict[str, Any]] = {}
    violations: list[dict[str, Any]] = []
    for cname in sorted(pkg_ids_by_chip.keys()):
        pkgs = sorted(pkg_ids_by_chip[cname])
        req = len(pkgs)
        lim = limits_upper.get(cname.upper())
        u_used = units_used_by_chip[cname]
        u_per = units_per_pkg_by_chip.get(cname, 1)
        min_repacked = math.ceil(u_used / max(1, u_per))
        usage[cname] = {
            "packages": pkgs,
            "count": req,
            "limit": lim,
            "units_used": u_used,
            "units_per_pkg": u_per,
            "minimum_if_repacked": min_repacked,
        }
        if lim is not None and req > lim:
            violations.append({
                "chip": cname,
                "required_packages": req,
                "available_packages": lim,
                "minimum_if_repacked": min_repacked,
                "packages": pkgs,
                "repack_can_fix": min_repacked <= lim,
            })

    return {
        "ok": len(violations) == 0,
        "usage": usage,
        "violations": violations,
    }


# ---------------------------------------------------------------------------
# 7. Pin-Level Event Causality Diagnostics & Isolated Subcircuit Testbench
# ---------------------------------------------------------------------------
def _trace_pin_upstream(cn: _CompiledNetlist, cid: str, pname: str, max_depth: int = 3) -> str:
    """Trace upstream driving chain for a component pin (e.g. 'U2.CTEN_N <- N17 <- U1.RCO_N')."""
    net = cn.get_pin_net(cid, pname)
    if not net:
        return f"{cid}.{pname} <- (悬空)"
    chain = [f"{cid}.{pname}", net]
    visited_nets = {net}
    cur_net = net
    for _ in range(max_depth):
        if cur_net in ("VCC", "GND"):
            break
        nodes = cn.net_nodes.get(cur_net, [])
        in_ports = [nd for nd in nodes if nd in cn.inputs]
        if in_ports:
            chain.append(f"INPUT({in_ports[0]})")
            break
        drivers: list[tuple[str, str]] = []
        for nd in nodes:
            if "." not in nd:
                continue
            dcid, dp = nd.split(".", 1)
            if dcid == cid and dp.upper() == pname.upper():
                continue
            comp_d = cn.comps.get(dcid)
            pinfo = resolve_pin(comp_d, dp) if comp_d else None
            if pinfo and pinfo.get("dir") in ("out", "inout"):
                drivers.append((dcid, dp))
        if not drivers:
            break
        if len(drivers) > 1:
            drv_str = "[" + ", ".join(f"{dc}.{dp}({cn.comp_chips[dc]['name']})" for dc, dp in drivers[:3]) + "]"
            chain.append(drv_str)
            break
        dcid, dp = drivers[0]
        chain.append(f"{dcid}.{dp}({cn.comp_chips[dcid]['name']})")
        # If combinational gate, step through its non-power inputs (reporting fan-in if >1)
        dchip = cn.comp_chips[dcid]
        if dchip["name"] in SEQ_CHIPS:
            break
        upins = dchip["units"].get(cn.comps[dcid]["unit"], {})
        in_nets = [
            nm for nm in dict.fromkeys(
                cn.get_pin_net(dcid, ip)
                for ip, info in upins.items()
                if info.get("dir") == "in"
            )
            if nm and nm not in ("VCC", "GND") and nm not in visited_nets
        ]
        if not in_nets:
            break
        if len(in_nets) > 1:
            chain.append("(" + ", ".join(in_nets[:3]) + ")")
            break
        next_net = in_nets[0]
        visited_nets.add(next_net)
        chain.append(next_net)
        cur_net = next_net
    return " <- ".join(chain)


def _cone_reaches_nets(
    cn: _CompiledNetlist,
    start_net: str | None,
    target_nets: dict[str, str],
    max_depth: int = 6,
) -> str | None:
    """BFS backward from start_net through combinational gates/resistors (stopping at SEQ_CHIPS) to find any net in target_nets."""
    if not start_net or not target_nets or start_net in ("VCC", "GND"):
        return None
    queue: list[tuple[str, int]] = [(start_net, 0)]
    visited: set[str] = {start_net}
    while queue:
        cur_net, depth = queue.pop(0)
        if cur_net in target_nets:
            return cur_net
        if depth >= max_depth or cur_net in ("VCC", "GND"):
            continue
        for nd in cn.net_nodes.get(cur_net, []):
            if "." not in nd:
                continue
            dcid, dp = nd.split(".", 1)
            comp_d = cn.comps.get(dcid)
            dchip = cn.comp_chips.get(dcid)
            if not comp_d or not dchip:
                continue
            dname = dchip["name"]
            if dname in SEQ_CHIPS:
                continue
            if dname == "RES":
                other = "B" if dp.upper() == "A" else "A"
                onet = cn.get_pin_net(dcid, other)
                if onet and onet not in ("VCC", "GND") and onet not in visited:
                    visited.add(onet)
                    queue.append((onet, depth + 1))
                continue
            pinfo = resolve_pin(comp_d, dp)
            if not pinfo or pinfo.get("dir") not in ("out", "inout"):
                continue
            upins = dchip["units"].get(comp_d["unit"], {})
            for ip, info in upins.items():
                if ip.upper() == dp.upper():
                    continue
                if info.get("dir") not in ("in", "inout"):
                    continue
                inet = cn.get_pin_net(dcid, ip)
                if inet and inet not in ("VCC", "GND") and inet not in visited:
                    visited.add(inet)
                    queue.append((inet, depth + 1))
    return None


_SEQ_SAMPLED_INPUT_PINS: dict[str, tuple[str, ...]] = {
    "74HC74": ("D",),
    "74HC191": ("CTEN_N", "D_U", "D0", "D1", "D2", "D3"),
    "74HC161": ("ENP", "ENT", "LD_N", "D0", "D1", "D2", "D3"),
    "74HC194": ("S0", "S1", "SR", "SL", "D0", "D1", "D2", "D3"),
    "74HC374": tuple(f"D{i}" for i in range(8)),
    "74HC573": tuple(f"D{i}" for i in range(8)),
}


def _build_causal_event_diagnostics(cn: _CompiledNetlist, events: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Summarize pin-level run-phase causal facts & driver traces for sequential devices."""
    if not events:
        return {}
    per_reg: dict[str, dict[str, Any]] = {}
    causal_findings: list[dict[str, Any]] = []

    pulse_net_sources: dict[str, str] = {}
    for src_cid, src_ev in events.items():
        for pnet, ppin in sorted(src_ev.get("self_clearing_pulse_nets") or ()):
            pulse_net_sources.setdefault(pnet, f"{src_cid}.{ppin}")

    for cid in sorted(events.keys()):
        ev = events[cid]
        entry: dict[str, Any] = {
            "chip": ev["chip"],
            "clock_edges": ev["clock_edges"],
            "enabled_edges": ev["enabled_edges"],
            "state_changes": ev["state_changes"],
            "load_events": ev["load_events"],
        }
        for key in ("async_load_state_changes", "async_clear_state_changes", "async_preset_state_changes",
                    "same_phase_reload", "visible_changes", "controls", "reload_controls"):
            if key in ev:
                entry[key] = ev[key]
        if ev.get("control_histogram"):
            entry["control_histogram"] = {k: dict(v) for k, v in ev["control_histogram"].items()}
        if ev.get("actions"):
            acts_nz = {k: v for k, v in ev["actions"].items() if v}
            if acts_nz:
                entry["actions"] = acts_nz
        if ev.get("derived_clk_triggers"):
            top_trigs = sorted(ev["derived_clk_triggers"].items(), key=lambda kv: (-kv[1], kv[0]))[:6]
            entry["derived_clk_triggers"] = dict(top_trigs)
        if ev["chip"] in ("74HC191", "74HC161") and ev["clock_edges"]:
            controls = ev.get("reload_controls", ev.get("controls", {}))
            levels = ", ".join(f"{pin}={level}" + ({0: "(加计数)", 1: "(减计数)"}.get(level, "")
                                if pin == "D_U" else "") for pin, level in controls.items())
            acts = ev.get("actions") or {}
            cnt_n = int(acts.get("count") or 0)
            load_n = int(acts.get("load") or 0)
            hold_n = int(acts.get("hold") or 0)
            clr_n = int(acts.get("clear") or 0)
            findings = []
            if ev["same_phase_reload"]:
                findings.append((
                    "COUNTER_TRANSIENT_RELOAD",
                    f"同拍异步回装或清零 {ev['same_phase_reload']} 次",
                    "LOAD_N" if ev["chip"] == "74HC191" else "CLR_N",
                ))
            if not ev["visible_changes"]:
                if ev["chip"] == "74HC161":
                    if clr_n > 0 and clr_n >= max(load_n, hold_n):
                        p_pin = "CLR_N"
                        p_fact = f"{ev['clock_edges']} 个时钟沿中被异步清零 {clr_n} 次（CLR_N 最高优先级，主导阻断），稳态未变；请优先检查 CLR_N 上游逻辑"
                    elif load_n > 0 and cnt_n == 0 and load_n >= hold_n:
                        p_pin = "LD_N"
                        p_fact = f"{ev['clock_edges']} 个时钟沿中发生 {load_n} 次同步装载、0 次实际计数、{hold_n} 次保持（LD_N 优先级高于 ENP/ENT，装载覆盖了计数机会），稳态未变；请优先检查 LD_N 上游极性/译码逻辑"
                    elif load_n > 0 and load_n >= hold_n:
                        p_pin = "LD_N"
                        p_fact = f"{ev['clock_edges']} 个时钟沿后稳态未变（装载 {load_n} 次、计数 {cnt_n} 次、保持 {hold_n} 次）；请优先检查 LD_N 与数据输入 D0..D3"
                    else:
                        blk = ev.get("blocked_by") or {}
                        p_pin = "ENT" if blk.get("ENT=0", 0) >= blk.get("ENP=0", 0) and blk.get("ENT=0", 0) > 0 else "ENP"
                        p_fact = f"{ev['clock_edges']} 个时钟沿后稳态未变（计数 0 次、保持 {hold_n} 次、装载 {load_n} 次、清零 {clr_n} 次）；请检查使能端 {p_pin}"
                else:
                    if load_n > 0 and cnt_n == 0 and load_n >= hold_n:
                        p_pin = "LOAD_N"
                        p_fact = f"{ev['clock_edges']} 个时钟沿中被异步置数阻断 {load_n} 次、0 次实际计数，稳态未变；请优先检查 LOAD_N 上游逻辑"
                    else:
                        p_pin = "LOAD_N" if ev["same_phase_reload"] else "CTEN_N"
                        p_fact = f"{ev['clock_edges']} 个时钟沿后稳态未变（计数 {cnt_n} 次、保持 {hold_n} 次）"
                findings.append(("COUNTER_NO_VISIBLE_PROGRESS", p_fact, p_pin))
            elif ev["chip"] == "74HC161" and load_n >= max(6, int(ev["clock_edges"] * 0.65)) and load_n >= 2 * max(1, cnt_n):
                findings.append((
                    "COUNTER_DOMINATED_BY_SYNC_LOAD",
                    f"{ev['clock_edges']} 个时钟沿中发生 {load_n} 次同步装载（占比 {round(load_n * 100 / ev['clock_edges'])}%），"
                    f"远高于实际计数 {cnt_n} 次（LD_N 低有效同步装载疑似极性接反，反复将计数清回初态）",
                    "LD_N",
                ))
            for code, fact, pin in findings:
                causal_findings.append({"component": cid, "chip": ev["chip"], "code": code,
                                        "driver_trace": _trace_pin_upstream(cn, cid, pin),
                                        "fact": f"{cid} {fact}；末态控制端：{levels}"})
        if ev["async_assertions"]:
            entry["async_assertions"] = dict(ev["async_assertions"])
        if ev.get("async_active_phases"):
            entry["async_active_phases"] = dict(ev["async_active_phases"])
        if ev["blocked_by"]:
            entry["blocked_by"] = dict(ev["blocked_by"])
        per_reg[cid] = entry

        # Generate concise factual causal hints for stuck or never-enabled sequential devices
        if ev["state_changes"] == 0:
            if ev["clock_edges"] == 0 and ev["chip"] != "74HC573":
                clk_net = cn.get_pin_net(cid, "CLK")
                hit_pnet = _cone_reaches_nets(cn, clk_net, pulse_net_sources)
                if hit_pnet:
                    src_pin = pulse_net_sources[hit_pnet]
                    causal_findings.append({
                        "component": cid,
                        "chip": ev["chip"],
                        "code": "TRANSIENT_ASYNC_PULSE_CLOCK",
                        "fact": (
                            f"{cid}.CLK 由同拍自清除异步脉冲网 {hit_pnet}（{src_pin} 在同拍内 1→0→1 自复位）驱动，"
                            f"稳态下无有效上升沿且硬件存在窄脉冲竞争风险；请改用保持整拍电平的数据位跳变（如高位 Q 及其反相）或同步使能/进位信号级联"
                        ),
                        "driver_trace": _trace_pin_upstream(cn, cid, "CLK"),
                    })
                else:
                    causal_findings.append({
                        "component": cid,
                        "chip": ev["chip"],
                        "fact": f"{cid} 在运行阶段收到 0 个有效时钟上升沿，状态未翻转",
                        "driver_trace": _trace_pin_upstream(cn, cid, "CLK"),
                    })
            elif ev["enabled_edges"] == 0 and ev["blocked_by"]:
                top_reason = max(ev["blocked_by"].items(), key=lambda kv: kv[1])[0]
                pin_hint = top_reason.split("=")[0].split(",")[0].strip()
                causal_findings.append({
                    "component": cid,
                    "chip": ev["chip"],
                    "fact": f"{cid} 收到 {ev['clock_edges']} 个时钟沿，但使能/控制脚全部被阻断 ({top_reason})",
                    "driver_trace": _trace_pin_upstream(cn, cid, pin_hint),
                })
            elif ev["async_assertions"]:
                top_async = max(ev["async_assertions"].items(), key=lambda kv: kv[1])[0]
                pin_hint = top_async.split("=")[0].split("+")[0].strip()
                causal_findings.append({
                    "component": cid,
                    "chip": ev["chip"],
                    "fact": f"{cid} 持续受异步控制有效影响 ({top_async})，状态保持不变",
                    "driver_trace": _trace_pin_upstream(cn, cid, pin_hint),
                })
            elif ev["clock_edges"] > 0 and pulse_net_sources:
                for in_pin in _SEQ_SAMPLED_INPUT_PINS.get(ev["chip"], ()):
                    in_net = cn.get_pin_net(cid, in_pin)
                    hit_pnet = _cone_reaches_nets(cn, in_net, pulse_net_sources)
                    if hit_pnet:
                        src_pin = pulse_net_sources[hit_pnet]
                        causal_findings.append({
                            "component": cid,
                            "chip": ev["chip"],
                            "code": "TRANSIENT_ASYNC_PULSE_INPUT",
                            "fact": (
                                f"{cid} 收到 {ev['clock_edges']} 个时钟沿但状态始终未变：{cid}.{in_pin} 采样了同拍自清除异步脉冲网 "
                                f"{hit_pnet}（{src_pin} 在同拍内 1→0→1 自恢复），下拍时钟沿到来时该脉冲早已消失；请改用保持整拍电平的状态译码或数据位信号"
                            ),
                            "driver_trace": _trace_pin_upstream(cn, cid, in_pin),
                        })
                        break

    out: dict[str, Any] = {"registers": per_reg}
    if causal_findings:
        out["causal_findings"] = causal_findings[:12]
    return out


_REG_CONTROL_AND_DATA_PINS: dict[str, tuple[str, ...]] = {
    "74HC191": ("CTEN_N", "LOAD_N", "D_U", "D0", "D1", "D2", "D3"),
    "74HC161": ("ENP", "ENT", "LD_N", "CLR_N", "D0", "D1", "D2", "D3"),
    "74HC74": ("D", "PRE_N", "CLR_N"),
    "74HC194": ("S0", "S1", "SR", "SL", "CLR_N", "D0", "D1", "D2", "D3"),
    "74HC374": tuple(f"D{i}" for i in range(8)),
    "74HC573": ("LE", *(f"D{i}" for i in range(8))),
}


def _collect_cone_register_deps(
    cn: _CompiledNetlist,
    start_net: str,
    reg_out_net_owner: dict[str, str],
) -> set[str]:
    """Full cycle-safe backward BFS through combinational cones & resistors (NO depth-6 cutoff!) returning ALL upstream register deps."""
    if not start_net or start_net in ("VCC", "GND") or not reg_out_net_owner:
        return set()
    found_regs: set[str] = set()
    visited_nets: set[str] = {start_net}
    q: deque[str] = deque([start_net])
    while q:
        net = q.popleft()
        if net in reg_out_net_owner:
            found_regs.add(reg_out_net_owner[net])
            continue
        for nd in cn.net_nodes.get(net, ()):
            if "." not in nd:
                continue
            cid, p_nm = nd.split(".", 1)
            ch = cn.comp_chips.get(cid)
            comp = cn.comps.get(cid)
            if not ch or not comp:
                continue
            cname = str(ch.get("name") or "")
            # Stop at sequential device boundaries (their outputs are handled by reg_out_net_owner above)
            if cname in SEQ_CHIPS:
                continue
            if cname == "RES":
                other = "B" if p_nm.upper() == "A" else "A"
                onet = cn.get_pin_net(cid, other)
                if onet and onet not in ("VCC", "GND") and onet not in visited_nets:
                    visited_nets.add(onet)
                    q.append(onet)
                continue
            pi = resolve_pin(comp, p_nm)
            if not pi or pi.get("dir") not in ("out", "inout"):
                continue
            unit_name = str(comp.get("unit") or next(iter((ch.get("units") or {}).keys()), "A")).upper()
            pins_def = (ch.get("units") or {}).get(unit_name) or {}
            for in_pn, in_meta in pins_def.items():
                if isinstance(in_meta, dict) and in_meta.get("dir") in ("in", "inout"):
                    in_net = cn.get_pin_net(cid, in_pn)
                    if in_net and in_net not in ("VCC", "GND") and in_net not in visited_nets:
                        visited_nets.add(in_net)
                        q.append(in_net)
    return found_regs


def _attach_cross_register_diagnostics(
    cn: _CompiledNetlist,
    events: dict[str, dict[str, Any]],
    ev_diag: dict[str, Any],
    run_only_states: list[dict[str, Any]],
    joint_period: int | None,
    *,
    has_varying_inputs: bool = False,
) -> None:
    """Attach circuit-agnostic per-register ratios/local periods and cross-register dependency findings (P1-05)."""
    if not events or not isinstance(ev_diag, dict):
        return
    regs_dict = ev_diag.get("registers")
    if not isinstance(regs_dict, dict) or not regs_dict:
        return

    # Map every sequential device's output nets -> owner component id
    reg_out_net_owner: dict[str, str] = {}
    for rcid in events:
        ch = cn.comp_chips.get(rcid)
        if not ch:
            continue
        comp = cn.comps.get(rcid)
        if not comp:
            continue
        unit_name = str(comp.get("unit") or next(iter((ch.get("units") or {}).keys()), "A")).upper()
        pins_def = (ch.get("units") or {}).get(unit_name) or {}
        for p_nm, p_meta in pins_def.items():
            if isinstance(p_meta, dict) and p_meta.get("dir") == "out":
                onm = cn.get_pin_net(rcid, p_nm)
                if onm and onm not in ("VCC", "GND"):
                    reg_out_net_owner[onm] = rcid

    by_clk_domain: dict[str, list[str]] = defaultdict(list)
    reg_deps: dict[str, list[str]] = {}
    reg_local_period: dict[str, int | None] = {}
    reg_has_xz: dict[str, bool] = {}

    for rcid, ev in sorted(events.items()):
        entry = regs_dict.get(rcid)
        if not isinstance(entry, dict):
            continue
        ce = int(ev.get("clock_edges") or 0)
        ee = int(ev.get("enabled_edges") or 0)
        clk_net = cn.get_pin_net(rcid, "CLK") or ""
        if clk_net:
            entry["clock_domain"] = clk_net
            if ce > 0:
                by_clk_domain[clk_net].append(rcid)
        if ce > 0:
            entry["enable_ratio"] = round(ee / ce, 4)

        # Full cycle-safe backward BFS (no depth truncation; finds ALL upstream register dependencies!)
        other_net_map = {nm: owner for nm, owner in reg_out_net_owner.items() if owner != rcid}
        deps: set[str] = set()
        if other_net_map:
            for pin_nm in _REG_CONTROL_AND_DATA_PINS.get(ev.get("chip", ""), ()):
                pnet = cn.get_pin_net(rcid, pin_nm)
                if not pnet or pnet in ("VCC", "GND"):
                    continue
                deps.update(_collect_cone_register_deps(cn, pnet, other_net_map))
        dep_list = sorted(deps)
        reg_deps[rcid] = dep_list
        if dep_list:
            entry["depends_on_registers"] = dep_list

        # Independent local period from run_only_states (skip non-autonomous runs or X/Z unknown states)
        loc_p: int | None = None
        seq_r = [str((row.get("regs") or {}).get(rcid, "")) for row in run_only_states] if run_only_states else []
        has_xz = any(("X" in x or "Z" in x) for x in seq_r)
        reg_has_xz[rcid] = has_xz
        if not has_varying_inputs and len(run_only_states) >= 4:
            if seq_r and all(seq_r) and not has_xz:
                loc_p, _ = _find_main_cycle(seq_r)
        reg_local_period[rcid] = loc_p
        if loc_p is not None:
            entry["observed_local_period"] = loc_p

    # Group-level neutral structural observation: autonomous same-clock, all-edge enabled, zero inter-register dependency
    if has_varying_inputs:
        return
    cross_findings: list[dict[str, Any]] = []
    for clk_net, rcids in sorted(by_clk_domain.items()):
        if len(rcids) < 2:
            continue
        free_group: list[str] = []
        for rcid in rcids:
            ev = events[rcid]
            ce = int(ev.get("clock_edges") or 0)
            ee = int(ev.get("enabled_edges") or 0)
            vc = int(ev.get("visible_changes") or 0)
            # P2-N05: Exclude registers with X/Z unknown states from confirmed free-running group!
            if ce > 0 and ee == ce and vc > 0 and not reg_deps.get(rcid) and not reg_has_xz.get(rcid, False):
                free_group.append(rcid)
        if len(free_group) >= 2:
            loc_periods = {r: reg_local_period.get(r) for r in free_group if reg_local_period.get(r) is not None}
            indep_lcm: int | None = None
            if len(loc_periods) == len(free_group) and all(isinstance(v, int) and v > 0 for v in loc_periods.values()):
                indep_lcm = 1
                for v in loc_periods.values():
                    indep_lcm = math.lcm(indep_lcm, int(v))
            lcm_note = (
                f"，独立周期 {loc_periods} 的最小公倍数 lcm={indep_lcm}"
                + (f"（与联合周期 {joint_period} 一致）" if joint_period == indep_lcm else f"（当前联合周期 {joint_period}）")
                if indep_lcm is not None
                else ""
            )
            cross_findings.append({
                "code": "SYNCHRONOUS_FREE_RUNNING_GROUP",
                "clock_domain": clk_net,
                "registers": free_group,
                "same_clock_domain": True,
                "control_dependency": False,
                "local_periods": loc_periods,
                "independent_period_lcm": indep_lcm,
                "observed_joint_period": joint_period,
                "fact": (
                    f"同钟域 ({clk_net}) 寄存器 {free_group} 在全部时钟沿均处于使能态且彼此无跨寄存器控制依赖（独立自由运行）{lcm_note}；"
                    "若这些寄存器本应存在级联/进位门控关系，请检查使能端或进位链连接（若为有意并行独立计数则可忽略）"
                ),
            })

    if cross_findings:
        ev_diag["cross_register_findings"] = cross_findings[:6]


def prepare_subcircuit(
    netlist: dict[str, Any],
    scope: list[str],
    *,
    boundary_inputs: dict[str, Any] | None = None,
    observe: list[str] | None = None,
    mode: str = "auto",
    allow_break_feedback: bool = False,
) -> dict[str, Any]:
    """Build an isolated, side-effect-free subcircuit netlist and boundary vector plan.

    Shared by BOTH `simulate_subcircuit()` and assertion pre-check so pre-check and
    runtime observe the EXACT same sub_netlist inputs, outputs, and registers.
    """
    if not isinstance(scope, list) or not scope:
        return {"ok": False, "code": "INVALID_SCOPE", "error": "scope 必须是非空器件 ID 列表"}

    cn = _CompiledNetlist(netlist)
    scope_set: set[str] = set()
    missing_cids: list[str] = []
    for raw_cid in scope:
        s = str(raw_cid or "").strip()
        if s in cn.comps:
            scope_set.add(s)
        else:
            matched = next((k for k in cn.comps if k.upper() == s.upper()), None)
            if matched:
                scope_set.add(matched)
            else:
                missing_cids.append(s)
    if missing_cids:
        return {
            "ok": False,
            "code": "UNKNOWN_SCOPE_COMPONENTS",
            "error": f"scope 中包含草稿中不存在的器件: {', '.join(missing_cids)}",
        }

    b_inputs = boundary_inputs if isinstance(boundary_inputs, dict) else {}
    b_inputs_by_upper = {str(k).strip().upper(): (str(k).strip(), v) for k, v in b_inputs.items() if str(k).strip()}

    sub_comps = [copy.deepcopy(c) for c in cn.netlist["components"] if c["id"] in scope_set]
    orig_inputs_by_name = {inp["name"]: copy.deepcopy(inp) for inp in cn.netlist["inputs"]}

    # Pre-check cross-boundary combinational feedback loops on the original netlist SCCs
    full_sim_probe = _Simulator(cn)
    feedback_cut_nets: list[str] = []
    for scc in full_sim_probe._sccs:
        if len(scc) <= 1:
            continue
        scc_has_in = False
        scc_has_out = False
        for nm in scc:
            for dcid in full_sim_probe._net_drivers.get(nm, []):
                if dcid in scope_set:
                    scc_has_in = True
                else:
                    scc_has_out = True
        if scc_has_in and scc_has_out:
            for nm in sorted(scc):
                if nm not in feedback_cut_nets:
                    feedback_cut_nets.append(nm)

    sub_nets: list[dict[str, Any]] = []
    sub_inputs_map: dict[str, dict[str, Any]] = {}
    sub_outputs_map: dict[str, dict[str, Any]] = {}
    unsafe_reasons: list[str] = []
    shared_multidriver_nets: list[str] = []
    needed_boundary_inputs: list[str] = []
    vectors_by_cycle: dict[int, dict[str, int]] = {}
    pinned_const_inputs: dict[str, int] = {}
    explicit_sweep_inputs: set[str] = set()
    max_vec_len = 0

    if feedback_cut_nets and not allow_break_feedback:
        unsafe_reasons.append(
            f"检测到跨边界反馈环路（涉及网络: {', '.join(feedback_cut_nets[:6])}），直接切分会隐藏环路交互；请扩大 scope 覆盖完整环路（或显式传 allow_break_feedback=true 做开环假设测试）"
        )

    def _apply_boundary_spec(net_nm: str, spec_v: Any) -> None:
        nonlocal max_vec_len
        if isinstance(spec_v, str) and spec_v.strip().lower() in ("clock", "reset_n", "reset"):
            kind = spec_v.strip().lower()
            sub_inputs_map[net_nm] = {"name": net_nm, "kind": kind, "default": 1 if kind == "reset_n" else 0}
        elif isinstance(spec_v, str) and spec_v.strip().lower() in ("signal", "sweep"):
            sub_inputs_map[net_nm] = {"name": net_nm, "kind": "signal", "default": 0}
            explicit_sweep_inputs.add(net_nm)
        elif isinstance(spec_v, list) and spec_v:
            sub_inputs_map[net_nm] = {"name": net_nm, "kind": "signal", "default": int(spec_v[0]) & 1}
            max_vec_len = max(max_vec_len, len(spec_v))
            for idx_v, val_v in enumerate(spec_v):
                vectors_by_cycle.setdefault(idx_v, {})[net_nm] = int(val_v) & 1
        else:
            cv = int(spec_v) & 1
            sub_inputs_map[net_nm] = {"name": net_nm, "kind": "signal", "default": cv}
            pinned_const_inputs[net_nm] = cv

    for net in cn.netlist["nets"]:
        nm = str(net.get("name") or "")
        nodes = [str(nd) for nd in (net.get("nodes") or [])]
        kept_nodes: list[str] = []
        has_scope_pin = False
        has_scope_input_pin = False
        has_scope_driver = False
        has_external_driver = False
        has_external_bidir_or_tri = False

        for nd in nodes:
            if nd in ("VCC", "GND"):
                kept_nodes.append(nd)
                continue
            if nd in orig_inputs_by_name:
                kept_nodes.append(nd)
                continue
            if "." in nd:
                dcid, dp = nd.split(".", 1)
                comp_d = cn.comps.get(dcid)
                chip_d = cn.comp_chips.get(dcid) or {}
                pinfo = (resolve_pin(comp_d, dp) if comp_d else None) or {}
                pdir = pinfo.get("dir", "")
                otype = str(chip_d.get("output_type") or "")
                if dcid in scope_set:
                    has_scope_pin = True
                    kept_nodes.append(nd)
                    if pdir == "in":
                        has_scope_input_pin = True
                    elif pdir in ("out", "inout"):
                        has_scope_driver = True
                else:
                    if pdir == "inout" or (pdir == "out" and otype in ("tristate", "open_drain")):
                        has_external_bidir_or_tri = True
                    if pdir in ("out", "inout"):
                        has_external_driver = True

        if not has_scope_pin:
            continue

        # Attach existing global inputs touched by kept_nodes
        for nd in kept_nodes:
            if nd in orig_inputs_by_name and nd not in sub_inputs_map:
                sub_inputs_map[nd] = copy.deepcopy(orig_inputs_by_name[nd])
                if orig_inputs_by_name[nd].get("kind") == "signal":
                    explicit_sweep_inputs.add(nd)

        # Reject ANY shared multi-driver, tristate, open-drain, or bidirectional coupling across boundary!
        if has_scope_driver and (has_external_driver or has_external_bidir_or_tri):
            shared_multidriver_nets.append(nm)
            unsafe_reasons.append(
                f"网络 {nm} 同时存在 scope 内部与外部驱动/三态/双向耦合，切分会隐藏多驱动冲突或总线交互，请扩大 scope 范围"
            )
            continue

        # If a net enters scope as an input and was driven ONLY externally (not VCC/GND/existing input)
        has_power_or_orig_in = any(nd in ("VCC", "GND") or nd in orig_inputs_by_name for nd in kept_nodes)
        if has_scope_input_pin and not has_scope_driver and not has_power_or_orig_in:
            if nm.upper() in b_inputs_by_upper:
                _, spec_v = b_inputs_by_upper[nm.upper()]
                _apply_boundary_spec(nm, spec_v)
                if nm not in kept_nodes:
                    kept_nodes.insert(0, nm)
            elif has_external_driver:
                needed_boundary_inputs.append(nm)

        # Allow overriding existing inputs via boundary_inputs too
        elif nm.upper() in b_inputs_by_upper and not has_scope_driver:
            _, spec_v = b_inputs_by_upper[nm.upper()]
            _apply_boundary_spec(nm, spec_v)
            if nm not in kept_nodes:
                kept_nodes.insert(0, nm)

        sub_nets.append({"name": nm, "nodes": kept_nodes})

        if has_scope_driver and nm not in ("VCC", "GND"):
            if observe is None or nm in observe or any(nm.upper() == str(o).upper() for o in observe):
                sub_outputs_map[nm] = {"name": nm, "net": nm}

    if unsafe_reasons or needed_boundary_inputs:
        return {
            "ok": False,
            "code": "UNSAFE_BOUNDARY",
            "isolated_scope": True,
            "scope": sorted(scope_set),
            "missing_boundary_inputs": sorted(set(needed_boundary_inputs)),
            "shared_multidriver_nets": sorted(set(shared_multidriver_nets)),
            "cross_boundary_feedback": list(feedback_cut_nets) if not allow_break_feedback else [],
            "unsafe_reasons": unsafe_reasons,
            "error": (
                "无法安全隔离仿真当前 scope："
                + (f"以下边界输入网络缺少 boundary_inputs 激励: {', '.join(sorted(set(needed_boundary_inputs)))}" if needed_boundary_inputs else "")
                + (("; " if needed_boundary_inputs else "") + "; ".join(unsafe_reasons) if unsafe_reasons else "")
            ).strip(),
            "hint": "请通过 boundary_inputs 明确指定边界激励（如 {'EN': 1, 'CLK': 'clock', 'A': 'sweep'}），或将耦合/冲突器件加入 scope 扩大验证范围。",
        }

    sub_net_names = {n["name"] for n in sub_nets}
    for out in cn.outputs:
        if out["net"] in sub_net_names:
            if observe is None or out["name"] in observe or out["net"] in observe:
                sub_outputs_map[out["name"]] = copy.deepcopy(out)

    sub_netlist = {
        "title": f"{cn.netlist.get('title') or '子电路'} [Scope: {','.join(sorted(scope_set)[:4])}]",
        "description": "Isolated subcircuit testbench (side-effect-free)",
        "components": sub_comps,
        "inputs": list(sub_inputs_map.values()),
        "outputs": list(sub_outputs_map.values()),
        "nets": sub_nets,
    }

    eff_mode = _detect_mode(_CompiledNetlist(sub_netlist), mode)
    vec_list: list[dict[str, int]] | None = None
    sweep_names = [
        inp["name"] for inp in sub_netlist["inputs"]
        if inp["name"] not in pinned_const_inputs and inp.get("kind") == "signal"
    ]
    vec_keys = {k for d in vectors_by_cycle.values() for k in d.keys()}
    sweep_names = [nm for nm in sweep_names if nm not in vec_keys]

    if max_vec_len > 0:
        base_rows = [{**pinned_const_inputs, **vectors_by_cycle.get(i, {})} for i in range(max_vec_len)]
        if sweep_names and eff_mode == "combinational":
            total_comb = len(base_rows) * (1 << len(sweep_names))
            if len(sweep_names) > 6 or total_comb > 64:
                return {
                    "ok": False,
                    "code": "INVALID_BOUNDARY_SPEC",
                    "error": f"组合边界向量 ({len(base_rows)} 拍) 与扫频输入 {sweep_names} 的笛卡尔积共 {total_comb} 行超过 64 行上限，请改为显式向量或减少扫频变量。",
                }
            vec_list = [
                {**row, **dict(zip(sweep_names, bits))}
                for row in base_rows
                for bits in itertools.product((0, 1), repeat=len(sweep_names))
            ]
        elif sweep_names and eff_mode == "sequential":
            return {
                "ok": False,
                "code": "INVALID_BOUNDARY_SPEC",
                "error": f"时序隔离仿真不能把周期向量与 'sweep' 扫频 ({', '.join(sweep_names)}) 混用；请为 {sweep_names} 指定常量 0/1 或长度匹配的向量序列。",
            }
        else:
            vec_list = base_rows
    elif pinned_const_inputs and eff_mode == "combinational":
        if not sweep_names:
            vec_list = [dict(pinned_const_inputs)]
        elif len(sweep_names) <= 6:
            vec_list = [
                {**pinned_const_inputs, **dict(zip(sweep_names, bits))}
                for bits in itertools.product((0, 1), repeat=len(sweep_names))
            ]
        else:
            return {
                "ok": False,
                "code": "INVALID_BOUNDARY_SPEC",
                "error": f"固定常量边界与 {len(sweep_names)} 个扫频输入 (>6) 混用超出 64 行上限，请缩小扫频范围或传显式向量。",
            }

    return {
        "ok": True,
        "sub_netlist": sub_netlist,
        "vec_list": vec_list,
        "scope": sorted(scope_set),
        "feedback_cut_nets": feedback_cut_nets,
    }


def simulate_subcircuit(
    netlist: dict[str, Any],
    scope: list[str],
    *,
    boundary_inputs: dict[str, Any] | None = None,
    observe: list[str] | None = None,
    mode: str = "auto",
    cycles: int = 16,
    reset_cycles: int = 1,
    check_self_start: bool = False,
    allow_break_feedback: bool = False,
) -> dict[str, Any]:
    """Side-effect-free isolated subcircuit testbench on a subset of components."""
    prep = prepare_subcircuit(
        netlist,
        scope,
        boundary_inputs=boundary_inputs,
        observe=observe,
        mode=mode,
        allow_break_feedback=allow_break_feedback,
    )
    if not prep.get("ok"):
        return prep
    res = simulate_netlist(
        prep["sub_netlist"],
        mode=mode,
        vectors=prep["vec_list"],
        cycles=cycles,
        reset_cycles=reset_cycles,
        check_self_start=check_self_start,
    )
    res["isolated_scope"] = True
    res["scope"] = prep["scope"]
    if prep["feedback_cut_nets"] and allow_break_feedback:
        res["assumption_warning"] = f"已按 allow_break_feedback=true 切断跨边界反馈环 ({', '.join(prep['feedback_cut_nets'][:6])})，局部通过不代表闭环通过。"
    return res


# ---------------------------------------------------------------------------
# Circuit-Agnostic Netlist Functional Semantic Summary (All 31+ Chips)
# ---------------------------------------------------------------------------
_SEM_SEQ_WIDTHS: dict[str, int] = {
    "74HC74": 1,
    "74HC161": 4,
    "74HC191": 4,
    "74HC194": 4,
    "74HC374": 8,
    "74HC573": 8,
}

_SEM_GROUP_INPUT_PINS: dict[str, tuple[str, ...]] = {
    "74HC48": ("A", "B", "C", "D"),
    "74HC138": ("A", "B", "C", "G1", "G2A_N", "G2B_N"),
    "74HC151": ("S0", "S1", "S2", "E_N"),
    "74HC153": ("S0", "S1", "E_N"),
    "SEG7_CC": ("a", "b", "c", "d", "e", "f", "g"),
    "SEG7_CA": ("a", "b", "c", "d", "e", "f", "g"),
}

_CARRY_PIN_NAMES = frozenset({"RCO", "RCO_N", "MAX_MIN"})


def _format_bool_from_minterms(var_names: list[str], ones: list[int], *, active_level: int = 1) -> str:
    """Format a compact boolean expression from minterms (<= 6 variables)."""
    n = len(var_names)
    total = 1 << n
    if not ones:
        return "const 0"
    if len(ones) == total:
        return "const 1"
    # Clean single-cube negation: e.g. NAND / NOR style when exactly 1 minterm is false
    zeros = [m for m in range(total) if m not in set(ones)]
    if active_level == 1 and len(zeros) == 1 and n >= 2:
        z = zeros[0]
        lits = [var_names[i] if ((z >> (n - 1 - i)) & 1) else f"~{var_names[i]}" for i in range(n)]
        return f"~({' & '.join(lits)})"
    # Clean 2- or 3-variable XOR / XNOR recognition
    if n in (2, 3):
        xor_ones = [m for m in range(total) if bin(m).count("1") % 2 == 1]
        xnor_ones = [m for m in range(total) if bin(m).count("1") % 2 == 0]
        if ones == xor_ones:
            return " ^ ".join(var_names)
        if ones == xnor_ones:
            return f"~({' ^ '.join(var_names)})"
    try:
        import logic_verifier as lv_mod
        implicants = lv_mod._qm_minimize(n, ones, [])
        terms = [lv_mod._implicant_to_expr(p, var_names) for p in implicants]
        expr = " | ".join(f"({t})" if " & " in t and len(terms) > 1 else t for t in terms)
    except Exception:
        expr = f"minterms({ones[:8]})"
    if len(expr) > 96:
        expr = expr[:93] + "..."
    return expr


def summarize_netlist_semantics(netlist: dict[str, Any]) -> dict[str, Any]:
    """Extract a concise, circuit-agnostic functional semantic summary directly from a netlist.

    Works uniformly for arbitrary combinational and sequential circuits (gates, decoders,
    MUXes, flip-flops, shift registers, counters, latches, displays). Never raises on
    incomplete or malformed drafts.
    """
    if not isinstance(netlist, dict) or not (netlist.get("components") or []):
        return {}
    try:
        cn = _CompiledNetlist(netlist)
    except Exception:
        return {}
    if not cn.comps:
        return {}

    # Derive hard electrical conflict warnings directly from authoritative check_erc() diagnostics
    # (covers VCC+GND shorts, reversed IC power, display COM mismatch, multi-totem shorts, and multi-net pins).
    root_conflicts: list[str] = []
    try:
        erc_sem = check_erc(netlist)
        for d in (erc_sem.get("diagnostics") or []):
            if isinstance(d, dict) and d.get("severity") == "error" and d.get("category") != "incomplete":
                msg_d = str(d.get("message") or "").strip()
                if msg_d and msg_d not in root_conflicts:
                    root_conflicts.append(msg_d)
    except Exception:
        root_conflicts = []

    sim = _Simulator(cn)
    if isinstance(cn.inputs, dict):
        primary_input_names = {str(k) for k in cn.inputs.keys() if k}
    else:
        primary_input_names = {str(inp.get("name") or "") for inp in cn.inputs if isinstance(inp, dict) and inp.get("name")}
    output_nets = {str(o.get("net") or "") for o in cn.outputs if isinstance(o, dict) and o.get("net")}
    seq_ids = sorted(cid for cid in cn.comps if cn.comp_chips[cid]["name"] in SEQ_CHIPS)

    # Map each net to its external input ports, driving component pins, load pins, and RES neighbors
    net_primary_inputs: dict[str, list[str]] = defaultdict(list)
    net_drivers_detail: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    net_loads_detail: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    res_adj: dict[str, list[tuple[str, str]]] = defaultdict(list)  # net -> [(res_cid, other_net)]
    for nm, nodes in cn.net_nodes.items():
        for nd in nodes:
            if nd in primary_input_names:
                net_primary_inputs[nm].append(nd)
                continue
            if nd not in cn.pin_meta:
                continue
            cid, pname = nd.split(".", 1)
            cname = cn.comp_chips[cid]["name"]
            if cname == "RES":
                other_p = "P2" if pname == "P1" else "P1"
                onet = cn.get_pin_net(cid, other_p)
                if onet and onet != nm:
                    res_adj[nm].append((cid, onet))
                continue
            pdir = cn.pin_meta[nd].get("dir", "")
            if pdir in ("out", "inout") or cname in ("SW", "PULLUP"):
                net_drivers_detail[nm].append((cid, pname, cname))
            if pdir in ("in", "inout"):
                net_loads_detail[nm].append((cid, pname, cname))

    # Pre-index net -> SCC index for O(|cone|) local evaluation
    net_to_scc_idx: dict[str, int] = {}
    for s_idx, scc in enumerate(sim._sccs):
        for nm in scc:
            net_to_scc_idx[nm] = s_idx

    # Pre-check which 74HC374/573 outputs are statically high-Z and which 74HC74 pairs are guaranteed complementary
    tristate_seq_disabled: set[str] = set()
    ff74_complementary: set[str] = set()
    for cid in seq_ids:
        cname = cn.comp_chips[cid]["name"]
        if cname in ("74HC374", "74HC573") and cn.get_pin_net(cid, "OE_N") == "VCC":
            tristate_seq_disabled.add(cid)
        elif cname == "74HC74":
            if cn.get_pin_net(cid, "PRE_N") == "VCC" or cn.get_pin_net(cid, "CLR_N") == "VCC":
                ff74_complementary.add(cid)

    def _direct_leaf_label(nm: str | None) -> tuple[bool, str, tuple[str, str] | None, bool]:
        """Return (is_leaf, label, optional (seq_cid, pin_name), is_const) for a net."""
        if not nm:
            return True, "FLOATING", None, False
        if nm == "VCC":
            return True, "1(VCC)", None, True
        if nm == "GND":
            return True, "0(GND)", None, True
        in_ports = net_primary_inputs.get(nm) or []
        if in_ports:
            return True, in_ports[0], None, False
        drvs = net_drivers_detail.get(nm) or []
        non_passive = [(c, p, ch) for c, p, ch in drvs if ch not in ("RES", "PULLUP")]
        has_pullup = any(ch == "PULLUP" for _, _, ch in drvs)
        has_res = bool(res_adj.get(nm))
        if not non_passive:
            if has_res:
                return False, nm, None, False
            if has_pullup:
                return True, "1(PULLUP)", None, True
            return True, f"UNDRIVEN({nm})", None, False
        if len(non_passive) == 1 and not has_res:
            cid, pname, cname = non_passive[0]
            if cname == "SW":
                bv = _sw_binding_value(cn, cid)
                if bv is not None:
                    return True, f"{bv}(SW:{cid})", None, True
                return True, f"SW:{cid}", None, False
            if cname in SEQ_CHIPS:
                if cid in tristate_seq_disabled:
                    return True, f"HIGH_Z({cid}.{pname})", (cid, pname), False
                return True, f"{cid}.{pname}", (cid, pname), False
            if cname == "74HC48":
                return True, f"{cid}.{pname}", None, False
        return False, nm, None, False

    cone_cache: dict[tuple[str | None, int, int, int], dict[str, Any]] = {}

    def _trace_comb_cone(
        target_net: str | None,
        *,
        active_level: int = 1,
        max_vars: int = 6,
        max_depth: int = 12,
    ) -> dict[str, Any]:
        """Back-trace combinational cone driving target_net and compute exact function if <= max_vars."""
        ckey = (target_net, active_level, max_vars, max_depth)
        if ckey in cone_cache:
            return cone_cache[ckey]

        is_leaf, leaf_lbl, seq_ref, is_const_leaf = _direct_leaf_label(target_net)
        if is_leaf:
            seq_deps = {seq_ref[0]} if seq_ref else set()
            out = {"text": leaf_lbl, "seq_deps": seq_deps, "is_const": is_const_leaf}
            cone_cache[ckey] = out
            return out

        assert target_net is not None
        cone_nets: set[str] = set()
        leaf_nets: dict[str, tuple[str, tuple[str, str] | None]] = {}
        const_leaf_vals: dict[str, int] = {}
        seq_deps: set[str] = set()
        visited_res_edges: set[tuple[str, str, str]] = set()
        has_cycle = False
        has_floating_or_unknown = False
        has_unsupported = False

        def _walk(nm: str, stack: set[str], depth: int) -> None:
            nonlocal has_cycle, has_floating_or_unknown, has_unsupported
            if depth > max_depth:
                has_unsupported = True
                return
            if nm in stack:
                has_cycle = True
                return
            il, lbl, sref, is_c = _direct_leaf_label(nm)
            if il:
                if sref:
                    seq_deps.add(sref[0])
                if lbl == "FLOATING" or lbl.startswith("UNDRIVEN(") or lbl.startswith("HIGH_Z("):
                    has_floating_or_unknown = True
                elif is_c:
                    if lbl.startswith("1("):
                        const_leaf_vals[nm] = 1
                    elif lbl.startswith("0("):
                        const_leaf_vals[nm] = 0
                else:
                    leaf_nets[nm] = (lbl, sref)
                return
            if nm in cone_nets:
                return
            cone_nets.add(nm)
            drvs = net_drivers_detail.get(nm) or []
            non_passive = [(c, p, ch) for c, p, ch in drvs if ch not in ("RES", "PULLUP")]
            res_neighbors = res_adj.get(nm) or []
            if not non_passive and not res_neighbors:
                has_floating_or_unknown = True
                return
            next_stack = stack | {nm}
            for cid, _pname, cname in non_passive:
                if cname in ("CD4007", "74HC245"):
                    has_unsupported = True
                    continue
                if cname == "SW":
                    bv = _sw_binding_value(cn, cid)
                    if bv is not None:
                        const_leaf_vals[nm] = bv
                    else:
                        leaf_nets[nm] = (f"SW:{cid}", None)
                    continue
                if cname in SEQ_CHIPS:
                    seq_deps.add(cid)
                    if cid in tristate_seq_disabled:
                        has_floating_or_unknown = True
                    else:
                        leaf_nets[nm] = (f"{cid}.{_pname}", (cid, _pname))
                    continue
                if cname == "74HC48":
                    leaf_nets[nm] = (f"{cid}.{_pname}", None)
                    continue
                unit_pins = cn.comp_chips[cid]["units"].get(cn.comps[cid]["unit"], {})
                for ip, info in unit_pins.items():
                    if info.get("dir") != "in":
                        continue
                    inet = cn.get_pin_net(cid, ip)
                    if inet is None:
                        has_floating_or_unknown = True
                    else:
                        _walk(inet, next_stack, depth + 1)
            for rcid, onet in res_neighbors:
                ekey = (rcid, min(nm, onet), max(nm, onet))
                if ekey in visited_res_edges:
                    continue
                visited_res_edges.add(ekey)
                _walk(onet, stack, depth + 1)

        _walk(target_net, set(), 0)

        def _finish(res_obj: dict[str, Any]) -> dict[str, Any]:
            cone_cache[ckey] = res_obj
            return res_obj

        if has_cycle:
            return _finish({"text": f"comb_cycle({target_net})", "seq_deps": seq_deps, "is_const": False})
        if has_floating_or_unknown:
            return _finish({"text": f"comb_incomplete({target_net})", "seq_deps": seq_deps, "is_const": False})
        if has_unsupported:
            return _finish({"text": f"comb({target_net})", "seq_deps": seq_deps, "is_const": False})

        # Group paired (Q, Q_N) of a 74HC74 ONLY when PRE_N/CLR_N guarantees complementarity
        var_entries: list[tuple[str, list[tuple[str, bool]], tuple[str, str] | None]] = []
        ff_idx: dict[str, int] = {}
        for lnet, (lbl, sref) in sorted(leaf_nets.items(), key=lambda kv: kv[1][0]):
            if (
                sref
                and cn.comp_chips[sref[0]]["name"] == "74HC74"
                and sref[0] in ff74_complementary
                and sref[1] in ("Q", "Q_N")
            ):
                fcid, fpin = sref
                inv = (fpin == "Q_N")
                if fcid in ff_idx:
                    var_entries[ff_idx[fcid]][1].append((lnet, inv))
                else:
                    ff_idx[fcid] = len(var_entries)
                    var_entries.append((f"{fcid}.Q", [(lnet, inv)], (fcid, "Q")))
            else:
                var_entries.append((lbl, [(lnet, False)], sref))

        if len(var_entries) > max_vars:
            # Hierarchical decomposition: stop backward walk at intermediate named gate-output nets
            # whose own sub-cone fits cleanly within <= max_vars (e.g. per-register decoders MIN_9_N / MIN_5_N)!
            sub_leaf_nets: dict[str, str] = {}
            sub_cone_nets: set[str] = set()
            sub_const_vals: dict[str, int] = {}
            sub_aborted = False

            def _walk_hier(nm: str, stack: set[str], depth: int) -> None:
                nonlocal sub_aborted
                if sub_aborted:
                    return
                if depth > max_depth or nm in stack:
                    sub_aborted = True
                    return
                il, lbl, _sref, is_c = _direct_leaf_label(nm)
                if il:
                    if is_c:
                        if lbl.startswith("1("):
                            sub_const_vals[nm] = 1
                        elif lbl.startswith("0("):
                            sub_const_vals[nm] = 0
                    else:
                        sub_leaf_nets[nm] = lbl
                    return
                # Candidate intermediate boundary: any non-target net with a clean sub-cone (<= 4 raw vars or single-reg decode)
                if nm != target_net and depth >= 1:
                    sub_info = _trace_comb_cone(nm, active_level=0 if nm.upper().endswith("_N") else 1, max_vars=min(max_vars, 4), max_depth=max_depth - depth)
                    stxt = str(sub_info.get("text") or "")
                    if stxt and not stxt.startswith(("comb(", "comb_cycle(", "comb_incomplete(", "unresolved(", "partial(")):
                        # Prefer stopping at multi-input/register-decode boundaries rather than trivial single-wire inverters
                        drvs_m = [x for x in (net_drivers_detail.get(nm) or []) if x[2] not in ("RES", "PULLUP")]
                        is_inv_only = len(drvs_m) == 1 and drvs_m[0][2] == "74HC04"
                        if not is_inv_only or not nm.upper().startswith("SYN_INV_"):
                            sub_leaf_nets[nm] = nm
                            return
                if nm in sub_cone_nets:
                    return
                sub_cone_nets.add(nm)
                drvs = [x for x in (net_drivers_detail.get(nm) or []) if x[2] not in ("RES", "PULLUP")]
                next_st = stack | {nm}
                for cid_m, _pm, cname_m in drvs:
                    if cname_m in ("CD4007", "74HC245", "SW") or cname_m in SEQ_CHIPS or cname_m == "74HC48":
                        sub_leaf_nets[nm] = nm
                        return
                    upins = cn.comp_chips[cid_m]["units"].get(cn.comps[cid_m]["unit"], {})
                    for ip, info in upins.items():
                        if info.get("dir") != "in":
                            continue
                        inet = cn.get_pin_net(cid_m, ip)
                        if inet is None:
                            sub_aborted = True
                            return
                        _walk_hier(inet, next_st, depth + 1)

            _walk_hier(target_net, set(), 0)
            if not sub_aborted and 1 <= len(sub_leaf_nets) <= max_vars and target_net in sub_cone_nets:
                hier_vars = sorted(sub_leaf_nets.items(), key=lambda kv: kv[1])
                h_scc_idx = sorted({net_to_scc_idx[nm] for nm in sub_cone_nets if nm in net_to_scc_idx})
                h_sccs = [
                    [nm for nm in sim._sccs[si] if nm in sub_cone_nets and nm not in sub_leaf_nets]
                    for si in h_scc_idx
                ]
                h_sccs = [s for s in h_sccs if s]
                h_local = sub_cone_nets | set(sub_leaf_nets.keys()) | set(sub_const_vals.keys()) | {"VCC", "GND"}
                h_saved = {nm: sim.net_val.get(nm, "Z") for nm in h_local}
                h_matched: list[int] = []
                h_unres = 0
                hn = len(hier_vars)
                try:
                    for m in range(1 << hn):
                        for nm in h_local:
                            sim.net_val[nm] = "Z"
                        sim.net_val["VCC"] = 1
                        sim.net_val["GND"] = 0
                        for cnm, cval in sub_const_vals.items():
                            sim.net_val[cnm] = cval
                        h_in: dict[str, int | str] = {}
                        for vi, (hnet, _hlbl) in enumerate(hier_vars):
                            bv = (m >> (hn - 1 - vi)) & 1
                            sim.net_val[hnet] = bv
                            for pnm in net_primary_inputs.get(hnet, ()):
                                h_in[pnm] = bv
                        r_conv = True
                        for scc in h_sccs:
                            scc_set = set(scc)
                            s_conv = False
                            for _ in range(16):
                                nv = sim._eval_drivers_for_nets(scc_set, h_in)
                                chg = False
                                for nm, val in nv.items():
                                    if nm in sub_leaf_nets:
                                        continue
                                    if val != sim.net_val.get(nm):
                                        sim.net_val[nm] = val
                                        chg = True
                                if not chg:
                                    s_conv = True
                                    break
                            if not s_conv:
                                r_conv = False
                                break
                        ov = sim.net_val.get(target_net) if r_conv else "X"
                        if ov not in (0, 1):
                            h_unres += 1
                        elif ov == active_level:
                            h_matched.append(m)
                finally:
                    for nm, old_v in h_saved.items():
                        sim.net_val[nm] = old_v

                if h_unres == 0:
                    h_names = [lbl for _, lbl in hier_vars]
                    h_is_const = False
                    if not h_matched:
                        top_expr = "NEVER_ACTIVE(const 1)" if active_level == 0 else "const 0"
                        h_is_const = True
                    elif len(h_matched) == (1 << hn):
                        top_expr = "STUCK_ACTIVE(const 0)" if active_level == 0 else "const 1"
                        h_is_const = True
                    else:
                        bexpr = _format_bool_from_minterms(h_names, h_matched, active_level=1)
                        top_expr = f"active(0) when ({bexpr})" if active_level == 0 else bexpr
                    defs: list[str] = []
                    for hnet, hlbl in hier_vars:
                        if hnet in sub_leaf_nets and not _direct_leaf_label(hnet)[0]:
                            si = _trace_comb_cone(hnet, active_level=0 if hnet.upper().endswith("_N") else 1, max_vars=min(max_vars, 4))
                            defs.append(f"{hlbl}: {si['text']}")
                    suffix = f" [where {'; '.join(defs[:6])}]" if defs else ""
                    return _finish({"text": f"{top_expr}{suffix}", "seq_deps": seq_deps, "is_const": h_is_const})

            sample_lbls = ", ".join(v[0] for v in var_entries[:4])
            return _finish({"text": f"comb({len(var_entries)} inputs: {sample_lbls}...)", "seq_deps": seq_deps, "is_const": False})

        # Determine if all variables are Q0..Q3 bits of a single 4-bit register
        single_reg_cid: str | None = None
        single_reg_bits: dict[int, int] = {}
        if var_entries:
            cids_seen = {v[2][0] for v in var_entries if v[2] is not None}
            if len(cids_seen) == 1 and all(
                v[2] is not None and v[2][1] in ("Q0", "Q1", "Q2", "Q3") for v in var_entries
            ):
                cand_cid = next(iter(cids_seen))
                if _SEM_SEQ_WIDTHS.get(cn.comp_chips[cand_cid]["name"]) == 4:
                    single_reg_cid = cand_cid
                    for vi, v in enumerate(var_entries):
                        assert v[2] is not None
                        single_reg_bits[int(v[2][1][1])] = vi

        # Restrict evaluation to only SCCs touching cone_nets (O(|cone|) instead of full graph!)
        touched_scc_indices = sorted({net_to_scc_idx[nm] for nm in cone_nets if nm in net_to_scc_idx})
        eval_sccs = [
            [nm for nm in sim._sccs[si] if nm in cone_nets and nm not in leaf_nets]
            for si in touched_scc_indices
        ]
        eval_sccs = [s for s in eval_sccs if s]
        local_nets = cone_nets | set(leaf_nets.keys()) | set(const_leaf_vals.keys()) | {"VCC", "GND"}
        saved_nv = {nm: sim.net_val.get(nm, "Z") for nm in local_nets}
        matched_minterms: list[int] = []
        unresolved_rows = 0
        n_vars = len(var_entries)
        try:
            for m in range(1 << n_vars):
                for nm in local_nets:
                    sim.net_val[nm] = "Z"
                sim.net_val["VCC"] = 1
                sim.net_val["GND"] = 0
                for cnm, cval in const_leaf_vals.items():
                    sim.net_val[cnm] = cval
                in_vals: dict[str, int | str] = {}
                for vi, (_vlbl, net_binds, _sref) in enumerate(var_entries):
                    bit_v = (m >> (n_vars - 1 - vi)) & 1
                    for lnet, is_inv in net_binds:
                        eff_v = (1 - bit_v) if is_inv else bit_v
                        sim.net_val[lnet] = eff_v
                        for pnm in net_primary_inputs.get(lnet, ()):
                            in_vals[pnm] = eff_v
                row_converged = True
                for scc in eval_sccs:
                    scc_set = set(scc)
                    scc_conv = False
                    for _ in range(16):
                        nv = sim._eval_drivers_for_nets(scc_set, in_vals)
                        changed = False
                        for nm, val in nv.items():
                            if nm in leaf_nets:
                                continue
                            if val != sim.net_val.get(nm):
                                sim.net_val[nm] = val
                                changed = True
                        if not changed:
                            scc_conv = True
                            break
                    if not scc_conv:
                        row_converged = False
                        break
                out_v = sim.net_val.get(target_net) if row_converged else "X"
                if out_v not in (0, 1):
                    unresolved_rows += 1
                elif out_v == active_level:
                    matched_minterms.append(m)
        finally:
            for nm, old_v in saved_nv.items():
                sim.net_val[nm] = old_v

        total_rows = 1 << n_vars
        if unresolved_rows == total_rows:
            return _finish({"text": f"unresolved({target_net})", "seq_deps": seq_deps, "is_const": False})
        if unresolved_rows > 0:
            # NEVER coerce partial X/Z rows (e.g. tristate high-Z, unpulled open-drain, partial truth table) into a deterministic boolean function!
            return _finish({
                "text": f"partial({target_net}, unresolved={unresolved_rows}/{total_rows})",
                "seq_deps": seq_deps,
                "is_const": False,
            })
        if not matched_minterms:
            txt = "NEVER_ACTIVE(const 1)" if active_level == 0 else "const 0"
            return _finish({"text": txt, "seq_deps": seq_deps, "is_const": True})
        if len(matched_minterms) == total_rows:
            txt = "STUCK_ACTIVE(const 0)" if active_level == 0 else "const 1"
            return _finish({"text": txt, "seq_deps": seq_deps, "is_const": True})

        if single_reg_cid is not None:
            matched_set = set(matched_minterms)
            reg_states: list[int] = []
            for st_int in range(16):
                m_idx = 0
                for vi in range(n_vars):
                    bpos = next(b for b, idx in single_reg_bits.items() if idx == vi)
                    bit_v = (st_int >> bpos) & 1
                    m_idx = (m_idx << 1) | bit_v
                if m_idx in matched_set:
                    reg_states.append(st_int)
            prefix = "active(0)" if active_level == 0 else "active(1)"
            if len(reg_states) <= 8:
                st_str = ",".join(str(x) for x in reg_states)
                txt = f"{prefix} when {single_reg_cid} in {{{st_str}}}"
            else:
                comp_states = [x for x in range(16) if x not in set(reg_states)]
                st_str = ",".join(str(x) for x in comp_states)
                txt = f"{prefix} when {single_reg_cid} not in {{{st_str}}}"
            return _finish({"text": txt, "seq_deps": seq_deps, "is_const": False, "reg_states": reg_states})

        var_names = [v[0] for v in var_entries]
        expr = _format_bool_from_minterms(var_names, matched_minterms, active_level=1)
        txt = f"active(0) when ({expr})" if active_level == 0 else expr
        return _finish({"text": txt, "seq_deps": seq_deps, "is_const": False})

    def _summarize_parallel_data(cid: str, width: int) -> tuple[str, list[int], set[str]]:
        """Summarize D0..D(width-1) of a counter/register/latch and return exact Q->D feedback bit indices."""
        labels: list[str] = []
        const_bits: list[str] = []
        all_const = True
        feedback_bits: list[int] = []
        deps: set[str] = set()
        for i in range(width):
            dn = cn.get_pin_net(cid, f"D{i}")
            qn = cn.get_pin_net(cid, f"Q{i}")
            if dn is not None and qn is not None and dn == qn:
                feedback_bits.append(i)
                labels.append(f"{cid}.Q{i}")
                all_const = False
                continue
            info = _trace_comb_cone(dn, active_level=1, max_vars=4)
            deps.update(info["seq_deps"] - {cid})
            t = info["text"]
            labels.append(t)
            if t == "0(GND)":
                const_bits.append("0")
            elif t == "1(VCC)":
                const_bits.append("1")
            else:
                all_const = False
        if len(feedback_bits) == width:
            return f"self {cid}.Q[{width - 1}:0] (直接回接自身输出)", feedback_bits, deps
        if all_const:
            msb_str = "".join(reversed(const_bits))
            return f"{msb_str} (const {int(msb_str, 2)})", feedback_bits, deps
        if width <= 4:
            return "[" + ", ".join(reversed(labels)) + "]", feedback_bits, deps
        return f"{width}-bit bus ({labels[0]}..{labels[-1]})", feedback_bits, deps

    def _append_self_fb_note(cid: str, cname: str, width: int, fb_bits: list[int], action_desc: str) -> None:
        if not fb_bits:
            return
        if len(fb_bits) == width:
            structural_notes.append(f"{cid} ({cname}) 全部并行数据端 D0..D{width - 1} 回接自身输出 Q，{action_desc}")
        else:
            b_str = ",".join(f"D{b}<-Q{b}" for b in fb_bits)
            structural_notes.append(f"{cid} ({cname}) 部分数据位回接自身输出 ({b_str})")

    sequential_devices: dict[str, dict[str, Any]] = {}
    cross_deps_set: set[tuple[str, str, str]] = set()
    structural_notes: list[str] = []

    def _record_deps(dst_cid: str, via: str, src_set: set[str]) -> None:
        for sc in sorted(src_set):
            if sc != dst_cid:
                cross_deps_set.add((sc, dst_cid, via))

    for cid in seq_ids:
        cname = cn.comp_chips[cid]["name"]
        entry: dict[str, Any] = {"chip": cname}
        if cname != "74HC573":
            clk_info = _trace_comb_cone(cn.get_pin_net(cid, "CLK"), active_level=1, max_vars=4)
            entry["clk"] = clk_info["text"]
            _record_deps(cid, "CLK", clk_info["seq_deps"])

        if cname == "74HC191":
            du = _trace_comb_cone(cn.get_pin_net(cid, "D_U"), active_level=1, max_vars=4)
            if du["text"] == "0(GND)":
                entry["direction"] = "UP(D_U=0)"
            elif du["text"] == "1(VCC)":
                entry["direction"] = "DOWN(D_U=1)"
            else:
                entry["direction"] = du["text"]
            _record_deps(cid, "D_U", du["seq_deps"])

            cten = _trace_comb_cone(cn.get_pin_net(cid, "CTEN_N"), active_level=0, max_vars=6)
            if cten["text"] == "0(GND)":
                entry["enable"] = "ALWAYS(CTEN_N=0)"
            elif cten["text"] == "1(VCC)":
                entry["enable"] = "DISABLED(CTEN_N=1)"
            else:
                entry["enable"] = cten["text"]
            _record_deps(cid, "CTEN_N", cten["seq_deps"])

            ld = _trace_comb_cone(cn.get_pin_net(cid, "LOAD_N"), active_level=0, max_vars=6)
            if ld["text"] == "1(VCC)":
                entry["async_load"] = "INACTIVE(LOAD_N=1)"
            elif ld["text"] == "0(GND)":
                entry["async_load"] = "STUCK_ACTIVE(LOAD_N=0)"
            else:
                entry["async_load"] = ld["text"]
            _record_deps(cid, "LOAD_N", ld["seq_deps"])

            d_txt, fb_bits, d_deps = _summarize_parallel_data(cid, 4)
            entry["load_data"] = d_txt
            _record_deps(cid, "D", d_deps)
            _append_self_fb_note(cid, cname, 4, fb_bits, "置数时将装回自身当前值")

        elif cname == "74HC161":
            enp = _trace_comb_cone(cn.get_pin_net(cid, "ENP"), active_level=1, max_vars=6)
            ent = _trace_comb_cone(cn.get_pin_net(cid, "ENT"), active_level=1, max_vars=6)
            if enp["text"] == "1(VCC)" and ent["text"] == "1(VCC)":
                entry["enable"] = "ALWAYS(ENP=1,ENT=1)"
            elif enp["text"] == "0(GND)" or ent["text"] == "0(GND)":
                entry["enable"] = f"DISABLED(ENP={enp['text']},ENT={ent['text']})"
            else:
                entry["enable"] = f"ENP={enp['text']}, ENT={ent['text']}"
            _record_deps(cid, "ENP", enp["seq_deps"])
            _record_deps(cid, "ENT", ent["seq_deps"])

            clr = _trace_comb_cone(cn.get_pin_net(cid, "CLR_N"), active_level=0, max_vars=6)
            entry["async_clear"] = "INACTIVE(CLR_N=1)" if clr["text"] == "1(VCC)" else ("STUCK_ACTIVE(CLR_N=0)" if clr["text"] == "0(GND)" else clr["text"])
            _record_deps(cid, "CLR_N", clr["seq_deps"])

            ld = _trace_comb_cone(cn.get_pin_net(cid, "LD_N"), active_level=0, max_vars=6)
            entry["sync_load"] = "INACTIVE(LD_N=1)" if ld["text"] == "1(VCC)" else ("STUCK_ACTIVE(LD_N=0)" if ld["text"] == "0(GND)" else ld["text"])
            _record_deps(cid, "LD_N", ld["seq_deps"])

            d_txt, fb_bits, d_deps = _summarize_parallel_data(cid, 4)
            entry["load_data"] = d_txt
            _record_deps(cid, "D", d_deps)
            _append_self_fb_note(cid, cname, 4, fb_bits, "同步置数时将装回自身当前值")

        elif cname == "74HC74":
            d_info = _trace_comb_cone(cn.get_pin_net(cid, "D"), active_level=1, max_vars=6)
            entry["D"] = d_info["text"]
            _record_deps(cid, "D", d_info["seq_deps"])
            pre = _trace_comb_cone(cn.get_pin_net(cid, "PRE_N"), active_level=0, max_vars=4)
            clr = _trace_comb_cone(cn.get_pin_net(cid, "CLR_N"), active_level=0, max_vars=4)
            entry["PRE_N"] = "INACTIVE(1)" if pre["text"] == "1(VCC)" else pre["text"]
            entry["CLR_N"] = "INACTIVE(1)" if clr["text"] == "1(VCC)" else clr["text"]
            _record_deps(cid, "PRE_N", pre["seq_deps"])
            _record_deps(cid, "CLR_N", clr["seq_deps"])

        elif cname == "74HC194":
            s1 = _trace_comb_cone(cn.get_pin_net(cid, "S1"), active_level=1, max_vars=4)
            s0 = _trace_comb_cone(cn.get_pin_net(cid, "S0"), active_level=1, max_vars=4)
            mode_map = {
                ("0(GND)", "0(GND)"): "HOLD(S1=0,S0=0)",
                ("0(GND)", "1(VCC)"): "SHIFT_RIGHT(S1=0,S0=1)",
                ("1(VCC)", "0(GND)"): "SHIFT_LEFT(S1=1,S0=0)",
                ("1(VCC)", "1(VCC)"): "PARALLEL_LOAD(S1=1,S0=1)",
            }
            entry["mode"] = mode_map.get((s1["text"], s0["text"]), f"S1={s1['text']}, S0={s0['text']}")
            _record_deps(cid, "S1", s1["seq_deps"])
            _record_deps(cid, "S0", s0["seq_deps"])
            clr = _trace_comb_cone(cn.get_pin_net(cid, "CLR_N"), active_level=0, max_vars=4)
            entry["CLR_N"] = "INACTIVE(1)" if clr["text"] == "1(VCC)" else clr["text"]
            _record_deps(cid, "CLR_N", clr["seq_deps"])
            dsr = _trace_comb_cone(cn.get_pin_net(cid, "DSR"), active_level=1, max_vars=6)
            dsl = _trace_comb_cone(cn.get_pin_net(cid, "DSL"), active_level=1, max_vars=6)
            entry["DSR"] = dsr["text"]
            entry["DSL"] = dsl["text"]
            _record_deps(cid, "DSR", dsr["seq_deps"])
            _record_deps(cid, "DSL", dsl["seq_deps"])
            d_txt, fb_bits, d_deps = _summarize_parallel_data(cid, 4)
            entry["load_data"] = d_txt
            _record_deps(cid, "D", d_deps)
            _append_self_fb_note(cid, cname, 4, fb_bits, "并行置数时将装回自身当前值")

        elif cname in ("74HC374", "74HC573"):
            if cname == "74HC573":
                le = _trace_comb_cone(cn.get_pin_net(cid, "LE"), active_level=1, max_vars=4)
                entry["LE"] = le["text"]
                _record_deps(cid, "LE", le["seq_deps"])
            oe = _trace_comb_cone(cn.get_pin_net(cid, "OE_N"), active_level=0, max_vars=4)
            entry["OE_N"] = "ENABLED(0)" if oe["text"] == "0(GND)" else ("HIGH_Z(1)" if oe["text"] == "1(VCC)" else oe["text"])
            _record_deps(cid, "OE_N", oe["seq_deps"])
            d_txt, fb_bits, d_deps = _summarize_parallel_data(cid, 8)
            entry["data_in"] = d_txt
            _record_deps(cid, "D", d_deps)
            _append_self_fb_note(cid, cname, 8, fb_bits, "无组合运算时将保持原态")

        sequential_devices[cid] = entry

    comb_outputs: dict[str, str] = {}
    for o in cn.outputs[:12]:
        oname = str(o.get("name") or "")
        onet = str(o.get("net") or "")
        if not oname or not onet:
            continue
        info = _trace_comb_cone(onet, active_level=1, max_vars=6)
        comb_outputs[oname] = info["text"]

    # Detect identical non-trivial input buses across same-model decoders/MUXes/displays (neutral structural fact)
    bus_groups: dict[tuple[str, tuple[str | None, ...]], list[str]] = defaultdict(list)
    for cid in sorted(cn.comps.keys()):
        cname = cn.comp_chips[cid]["name"]
        pins = _SEM_GROUP_INPUT_PINS.get(cname)
        if not pins:
            continue
        sig = tuple(cn.get_pin_net(cid, p) for p in pins)
        if any(s not in (None, "VCC", "GND") for s in sig):
            bus_groups[(cname, sig)].append(cid)
    for (cname, sig), cids in bus_groups.items():
        if len(cids) >= 2:
            pins = _SEM_GROUP_INPUT_PINS[cname]
            structural_notes.append(
                f"{' 与 '.join(cids)} ({cname}) 共享输入总线 ({','.join(pins)}) = ({','.join(str(x) for x in sig)})"
            )

    for nm, drvs in sorted(net_drivers_detail.items()):
        if nm in ("VCC", "GND") or nm in output_nets:
            continue
        if net_loads_detail.get(nm) or res_adj.get(nm):
            continue
        carry_drvs = [f"{c}.{p}" for c, p, ch in drvs if ch in SEQ_CHIPS and p in _CARRY_PIN_NAMES]
        if carry_drvs:
            structural_notes.append(f"网络 '{nm}' 仅连接进位/极值输出脚 {', '.join(carry_drvs)}，无任何负载接收端")

    cross_deps_list = [
        f"{sc} -> {dc}.{via}" for sc, dc, via in sorted(cross_deps_set)
    ]
    if len(seq_ids) >= 2 and not cross_deps_list:
        structural_notes.append("多片时序器件间未检测到跨级时钟/使能/数据依赖")

    summary: dict[str, Any] = {}
    if root_conflicts:
        summary["semantics_unreliable"] = True
        summary["root_conflicts"] = root_conflicts[:8]
        structural_notes.insert(
            0,
            "网表存在底层电气短路/多网冲突，以下语义推导可能受并查集桥接污染，请优先修复冲突后再判定逻辑",
        )
    if sequential_devices:
        summary["sequential_devices"] = sequential_devices
        summary["cross_stage_dependencies"] = cross_deps_list
    if comb_outputs and (not sequential_devices or len(comb_outputs) <= 8):
        summary["outputs"] = comb_outputs
    if structural_notes:
        summary["structural_notes"] = structural_notes[:10]
    return summary


def check_comb_oscillation(netlist: dict[str, Any]) -> dict[str, Any]:
    """Classify pure-combinational feedback loops prior to committing a netlist patch.

    Evaluates BOTH single-gate self-feedback and multi-gate pure-combinational SCCs via actual
    fixed-point simulation across mixed input vectors (NEVER rejects constant-clamped feedback
    like NAND(Y, GND)=1, and catches gated ring oscillators like EN = A & ~B!).
    """
    if not isinstance(netlist, dict) or not (netlist.get("components") or []):
        return {"ok": True, "hard_oscillations": [], "bistable_warnings": []}
    try:
        cn = _CompiledNetlist(netlist)
    except Exception:
        return {"ok": True, "hard_oscillations": [], "bistable_warnings": []}

    hard_osc: list[dict[str, Any]] = []
    bistable_warns: list[dict[str, Any]] = []
    undriven_loop_warns: list[dict[str, Any]] = []

    sim = _Simulator(cn)

    # Identify pure-combinational cyclic SCCs (including single-gate self-loops!)
    pure_comb_cyclic_sccs: list[list[str]] = []
    for scc in sim._sccs:
        scc_set = set(scc)
        has_active_loop = len(scc) > 1 or any(nm in sim._self_loop_nets for nm in scc)
        if not has_active_loop:
            continue
        has_seq = any(
            cn.comp_chips[cid]["name"] in SEQ_CHIPS
            for nm in scc_set
            for cid in sim._net_drivers.get(nm, [])
        )
        has_active_gate = any(
            cn.comp_chips[cid]["name"] not in ("RES", "CD4007")
            for nm in scc_set
            for cid in sim._net_drivers.get(nm, [])
        )
        if has_active_gate and not has_seq:
            pure_comb_cyclic_sccs.append(sorted(scc_set))

    if not pure_comb_cyclic_sccs:
        return {"ok": True, "hard_oscillations": [], "bistable_warnings": [], "undriven_loop_warnings": []}

    # Check ERC undriven/floating inputs once so multi-gate feedback loops (e.g. RS latch) with
    # unfinished external inputs are treated as incomplete wiring ("missing driver"), NOT oscillation!
    erc_for_osc = check_erc(netlist)
    undriven_by_pin: dict[tuple[str, str], dict[str, Any]] = {}
    for d_item in (erc_for_osc.get("diagnostics") or []):
        if isinstance(d_item, dict) and d_item.get("code") in ("FLOATING_INPUT", "UNDRIVEN_INPUT"):
            dcid = str(d_item.get("component") or "")
            dpin = str(d_item.get("pin") or "")
            if dcid and dpin:
                undriven_by_pin[(dcid, dpin)] = d_item

    # Build real directed net-to-net adjacency inside combinational gates for accurate cycle traces
    dir_adj: dict[str, list[str]] = defaultdict(list)
    self_gate_info: dict[str, tuple[str, str, str, str]] = {}  # net -> (cid, cname, out_pin, in_pin)
    for cid, comp in cn.comps.items():
        chip = cn.comp_chips[cid]
        cname = chip["name"]
        if cname in SEQ_CHIPS or chip["category"] == "peripheral" or cname in ("RES", "CD4007", "74HC245"):
            continue
        upins = chip["units"].get(comp["unit"], {})
        in_pins = [(pn, cn.get_pin_net(cid, pn)) for pn, info in upins.items() if info.get("dir") == "in"]
        out_pins = [(pn, cn.get_pin_net(cid, pn)) for pn, info in upins.items() if info.get("dir") == "out"]
        for ip, inet in in_pins:
            if not inet or inet in ("VCC", "GND"):
                continue
            for op, onet in out_pins:
                if not onet or onet in ("VCC", "GND"):
                    continue
                if inet == onet and inet not in self_gate_info:
                    self_gate_info[inet] = (cid, cname, op, ip)
                if onet not in dir_adj[inet]:
                    dir_adj[inet].append(onet)

    def _find_real_cycle(scc_nets: list[str]) -> list[str]:
        scc_set = set(scc_nets)
        for nm in scc_nets:
            if nm in self_gate_info:
                cid, _cname, op, ip = self_gate_info[nm]
                return [f"{cid}.{op}", nm, f"{cid}.{ip}", f"{cid}.{op}"]
        start = scc_nets[0]
        # Simple DFS inside scc_set to extract a genuine directed cycle
        path: list[str] = [start]
        pos: dict[str, int] = {start: 0}
        visited_s: set[str] = set()

        def _dfs(u: str) -> list[str] | None:
            visited_s.add(u)
            for v in dir_adj.get(u, []):
                if v not in scc_set:
                    continue
                if v in pos:
                    return path[pos[v]:] + [v]
                if v not in visited_s:
                    pos[v] = len(path)
                    path.append(v)
                    found = _dfs(v)
                    if found is not None:
                        return found
                    path.pop()
                    pos.pop(v, None)
            return None

        cyc = _dfs(start)
        return cyc if cyc else (scc_nets[:8] + [scc_nets[0]])

    # Build mixed input probe vectors: exhaustive for <=5 inputs (<=32 vectors), or deterministic mixed bank!
    in_names = [inp["name"] for inp in (cn.netlist.get("inputs") or []) if isinstance(inp, dict) and inp.get("name")]
    base_in: dict[str, int] = {inp["name"]: int(inp.get("default", 0)) for inp in (cn.netlist.get("inputs") or []) if isinstance(inp, dict) and inp.get("name")}
    probe_vecs: list[dict[str, int]] = []
    seen_vecs: set[tuple[int, ...]] = set()

    def _add_vec(v: dict[str, int]) -> None:
        key_v = tuple(v[k] for k in in_names)
        if key_v not in seen_vecs:
            seen_vecs.add(key_v)
            probe_vecs.append(v)

    _add_vec(base_in)
    if in_names:
        if len(in_names) <= 5:
            for bits in itertools.product((0, 1), repeat=len(in_names)):
                _add_vec(dict(zip(in_names, bits)))
        else:
            _add_vec({k: 0 for k in in_names})
            _add_vec({k: 1 for k in in_names})
            _add_vec({k: (i % 2) for i, k in enumerate(in_names)})
            _add_vec({k: (1 - (i % 2)) for i, k in enumerate(in_names)})
            # Single-bit flips from all-0 and all-1 (catches gated EN = A & ~B oscillators!)
            for k in in_names[:12]:
                v0 = {nm: 0 for nm in in_names}
                v0[k] = 1
                _add_vec(v0)
                v1 = {nm: 1 for nm in in_names}
                v1[k] = 0
                _add_vec(v1)

    unconv_nets: set[str] = set()
    for pv in probe_vecs:
        sim.init_state()
        if not sim.settle(pv):
            unconv_nets.update(sim.unconverged_nets)

    for scc_nets in pure_comb_cyclic_sccs:
        cyc_path = _find_real_cycle(scc_nets)
        is_single_self_fb = (len(scc_nets) == 1 and scc_nets[0] in self_gate_info)
        # P1-06: Direct single-gate self-feedback inside ANY SCC is NEVER excused by unrelated floating inputs!
        self_fb_nets_in_scc = [nm for nm in scc_nets if nm in self_gate_info]
        if is_single_self_fb or (self_fb_nets_in_scc and any(nm in unconv_nets for nm in self_fb_nets_in_scc)):
            s_net = scc_nets[0] if is_single_self_fb else self_fb_nets_in_scc[0]
            if s_net in unconv_nets:
                cid, cname, op, ip = self_gate_info[s_net]
                hard_osc.append({
                    "kind": "single_gate_self_feedback",
                    "component": cid,
                    "chip": cname,
                    "net": s_net,
                    "cycle": [f"{cid}.{op}", s_net, f"{cid}.{ip}", f"{cid}.{op}"],
                    "message": f"组合门 {cid} ({cname}) 的输出 {cid}.{op} 通过网络 '{s_net}' 直接回接自身输入 {cid}.{ip}，形成无稳定解的单级自激振荡环路",
                })
                continue
        if not is_single_self_fb:
            scc_set = set(scc_nets)
            ring_gates = sorted({cid for nm in scc_set for cid in sim._net_drivers.get(nm, [])})
            missing_ring_inputs: list[dict[str, Any]] = []
            for rcid in ring_gates:
                rcomp = cn.comps.get(rcid)
                rchip = cn.comp_chips.get(rcid)
                if not rcomp or not rchip:
                    continue
                upins = rchip["units"].get(rcomp["unit"], {})
                for ip, info in upins.items():
                    if info.get("dir") != "in":
                        continue
                    inet = cn.get_pin_net(rcid, ip)
                    if inet in scc_set:
                        continue
                    u_diag = undriven_by_pin.get((rcid, ip))
                    if u_diag is not None:
                        port_ex = None
                        if inet:
                            for port in cn.inputs:
                                if port.casefold() == inet.casefold() and port not in cn.net_nodes.get(inet, []):
                                    port_ex = {"net": inet, "nodes": [port]}
                                    break
                        missing_ring_inputs.append({
                            "pin": f"{rcid}.{ip}",
                            "comp": rcid,
                            "pin_name": ip,
                            "net": inet,
                            "code": u_diag.get("code"),
                            **({"connect_example": port_ex} if port_ex else {}),
                        })
            if missing_ring_inputs:
                # P1-06: Probe binary assignments for the missing ring inputs!
                # A true bistable latch (e.g. cross-coupled 2-NAND/2-NOR RS latch) converges under ALL 0/1
                # assignments, whereas a gated odd ring oscillator (e.g. NAND(EN,Y3)->INV->INV with EN floating)
                # oscillates when EN=1 and MUST still be hard-rejected!
                osc_under_hyp = False
                try:
                    hyp_nl = copy.deepcopy(netlist)
                    hyp_in_names: list[str] = []
                    existing_in_set = {str(i.get("name") or "") for i in (hyp_nl.get("inputs") or []) if isinstance(i, dict)}
                    hyp_nets_by_name = {
                        str(n.get("name") or ""): n
                        for n in (hyp_nl.get("nets") or [])
                        if isinstance(n, dict) and n.get("name")
                    }
                    for m_idx, mi in enumerate(missing_ring_inputs):
                        h_net = mi.get("net")
                        h_in = f"__OSC_PROBE_{m_idx}__"
                        while h_in in existing_in_set:
                            h_in += "_"
                        existing_in_set.add(h_in)
                        hyp_nl.setdefault("inputs", []).append({"name": h_in, "kind": "signal", "default": 0})
                        hyp_in_names.append(h_in)
                        if h_net and h_net in hyp_nets_by_name:
                            hyp_nets_by_name[h_net].setdefault("nodes", []).append(h_in)
                        else:
                            new_nm = f"__OSC_NET_{m_idx}__"
                            hyp_nl.setdefault("nets", []).append({"name": new_nm, "nodes": [h_in, mi["pin"]]})
                    hyp_cn = _CompiledNetlist(hyp_nl)
                    hyp_sim = _Simulator(hyp_cn)
                    # Build bounded assignment bank (exhaustive up to 3 missing inputs = 8 combos, else corners)
                    if len(hyp_in_names) <= 3:
                        hyp_combos = list(itertools.product((0, 1), repeat=len(hyp_in_names)))
                    else:
                        hyp_combos = [
                            tuple(0 for _ in hyp_in_names),
                            tuple(1 for _ in hyp_in_names),
                            tuple(i % 2 for i in range(len(hyp_in_names))),
                            tuple(1 - (i % 2) for i in range(len(hyp_in_names))),
                        ]
                    base_hyp = {**base_in}
                    for hc in hyp_combos:
                        vec_h = dict(base_hyp)
                        for hn, hv in zip(hyp_in_names, hc):
                            vec_h[hn] = hv
                        hyp_sim.init_state()
                        if not hyp_sim.settle(vec_h):
                            if any(nm in hyp_sim.unconverged_nets for nm in scc_nets):
                                osc_under_hyp = True
                                break
                except Exception:
                    osc_under_hyp = False

                if not osc_under_hyp:
                    parts_m: list[str] = []
                    for mi in missing_ring_inputs:
                        ex_s = (
                            f"（同名端口未入网，补接示例：{json.dumps(mi['connect_example'], ensure_ascii=False, separators=(',', ':'))}）"
                            if mi.get("connect_example")
                            else ""
                        )
                        net_lbl = f"网络 '{mi['net']}'" if mi.get("net") else "悬空未连接"
                        parts_m.append(f"{mi['pin']} ({net_lbl}){ex_s}")
                    undriven_loop_warns.append({
                        "kind": "comb_loop_undriven_inputs",
                        "nets": scc_nets[:12],
                        "undriven_inputs": [
                            {k: v for k, v in mi.items() if k not in ("comp", "pin_name")}
                            for mi in missing_ring_inputs
                        ],
                        "message": f"反馈环路上的门存在未驱动输入（缺少驱动，按接线未完成处理）：{'；'.join(parts_m)}",
                    })
                    continue
        if any(nm in unconv_nets for nm in scc_nets) or (not is_single_self_fb and locals().get("osc_under_hyp")):
            if is_single_self_fb:
                cid, cname, op, ip = self_gate_info[scc_nets[0]]
                hard_osc.append({
                    "kind": "single_gate_self_feedback",
                    "component": cid,
                    "chip": cname,
                    "net": scc_nets[0],
                    "cycle": cyc_path,
                    "message": f"组合门 {cid} ({cname}) 的输出 {cid}.{op} 通过网络 '{scc_nets[0]}' 直接回接自身输入 {cid}.{ip}，形成无稳定解的单级自激振荡环路",
                })
            else:
                hard_osc.append({
                    "kind": "comb_ring_oscillation",
                    "nets": scc_nets[:12],
                    "cycle": cyc_path,
                    "message": f"检测到无稳定解的多级组合反馈振荡环路: {' -> '.join(cyc_path[:10])}",
                })
        else:
            bistable_warns.append({
                "kind": "comb_bistable_loop",
                "nets": scc_nets[:12],
                "cycle": cyc_path,
                "message": f"检测到具有稳定不动点的组合反馈环（可能为合法锁存器或恒定钳位，请务必仿真验证）: {' -> '.join(cyc_path[:10])}",
            })

    return {
        "ok": len(hard_osc) == 0,
        "hard_oscillations": hard_osc,
        "bistable_warnings": bistable_warns,
        "undriven_loop_warnings": undriven_loop_warns,
    }


_VALID_WHEN_OPS = frozenset({"eq", "ne", "lt", "le", "gt", "ge", "in", "min", "max"})
_VALID_EXPECT_ACTIONS = frozenset({"count", "load", "hold", "clear", "preset", "shift"})


def _validate_reg_cond(cond: Any, label: str) -> str | None:
    if isinstance(cond, bool):
        return f"{label} 条件不能是布尔值"
    if isinstance(cond, int):
        return None
    if isinstance(cond, str) and cond.isdigit():
        return None
    if isinstance(cond, list):
        if not cond or any(isinstance(x, bool) or not isinstance(x, int) for x in cond):
            return f"{label} 条件列表必须为非空整数数组"
        return None
    if isinstance(cond, dict):
        if not cond:
            return f"{label} 条件对象不能为空"
        bad_ops = [k for k in cond.keys() if k not in _VALID_WHEN_OPS]
        if bad_ops:
            return f"{label} 包含不支持的比较操作符 {bad_ops}（仅支持 {sorted(_VALID_WHEN_OPS)}）"
        for k, v in cond.items():
            if k == "in":
                if not isinstance(v, list) or not v or any(isinstance(x, bool) or not isinstance(x, int) for x in v):
                    return f"{label}.in 必须为非空整数数组"
            elif isinstance(v, bool) or not isinstance(v, int):
                return f"{label}.{k} 必须是整数"
        return None
    return f"{label} 条件格式无效: {cond!r}"


def _match_reg_cond(val: int | None, cond: Any) -> bool:
    if val is None:
        return False
    if isinstance(cond, int) and not isinstance(cond, bool):
        return val == cond
    if isinstance(cond, str) and cond.isdigit():
        return val == int(cond)
    if isinstance(cond, list):
        return val in {int(x) for x in cond if isinstance(x, int) and not isinstance(x, bool)}
    if isinstance(cond, dict):
        if "eq" in cond and val != int(cond["eq"]):
            return False
        if "ne" in cond and val == int(cond["ne"]):
            return False
        if "lt" in cond and not (val < int(cond["lt"])):
            return False
        if "le" in cond and not (val <= int(cond["le"])):
            return False
        if "gt" in cond and not (val > int(cond["gt"])):
            return False
        if "ge" in cond and not (val >= int(cond["ge"])):
            return False
        if "in" in cond and isinstance(cond["in"], list):
            if val not in {int(x) for x in cond["in"] if isinstance(x, int) and not isinstance(x, bool)}:
                return False
        if "min" in cond and val < int(cond["min"]):
            return False
        if "max" in cond and val > int(cond["max"]):
            return False
        return True
    return False


def _classify_edge_action(cname: str, snap: dict[str, Any]) -> tuple[str, str]:
    """Single source of truth for clocked register edge action & dominant control pin."""
    if cname == "74HC161":
        if snap.get("CLR_N") == 0:
            return "clear", "CLR_N"
        if snap.get("CLR_N") != 1:
            return "unknown", "CLR_N"
        if snap.get("LD_N") == 0:
            return "load", "LD_N"
        if snap.get("LD_N") != 1:
            return "unknown", "LD_N"
        enp, ent = snap.get("ENP"), snap.get("ENT")
        if enp == 1 and ent == 1:
            return "count", "ENT"
        if enp == "X" or ent == "X":
            return "unknown", "ENP" if enp == "X" else "ENT"
        if ent == 0:
            return "hold", "ENT"
        return "hold", "ENP"
    if cname == "74HC191":
        if snap.get("LOAD_N") == 0:
            return "load", "LOAD_N"
        if snap.get("LOAD_N") == "X":
            return "unknown", "LOAD_N"
        if snap.get("LOAD_N") == 1 and snap.get("CTEN_N") == 0:
            return "count", "CTEN_N"
        if snap.get("CTEN_N") == "X":
            return "unknown", "CTEN_N"
        if snap.get("CTEN_N") == 1:
            return "hold", "CTEN_N"
        return "unknown", "LOAD_N"
    if cname == "74HC74":
        pre, clr = snap.get("PRE_N"), snap.get("CLR_N")
        if pre == 1 and clr == 1:
            return "load", "D"
        if clr == 0 and pre == 1:
            return "clear", "CLR_N"
        if pre == 0 and clr == 1:
            return "preset", "PRE_N"
        if pre == 0 and clr == 0:
            return "clear", "CLR_N"
        return "unknown", "PRE_N" if pre != 1 else "CLR_N"
    if cname == "74HC194":
        if snap.get("CLR_N") == 0:
            return "clear", "CLR_N"
        if snap.get("CLR_N") != 1:
            return "unknown", "CLR_N"
        s1, s0 = snap.get("S1"), snap.get("S0")
        if s1 == 0 and s0 == 0:
            return "hold", "S0"
        if s1 == 1 and s0 == 1:
            return "load", "S1"
        if (s1, s0) in ((0, 1), (1, 0)):
            return "shift", "S1"
        return "unknown", "S1"
    if cname == "74HC374":
        return "load", "CLK"
    return "unknown", "CLK"


def verify_register_transitions(
    netlist: dict[str, Any],
    rules: list[dict[str, Any]],
    *,
    cycles: int = 128,
    reset_cycles: int = 1,
    initial_states: list[dict[str, int]] | None = None,
    inputs: dict[str, int] | None = None,
) -> dict[str, Any]:
    """General register-level transition verifier (P2-1, hardened against P0-1/P0-2/P0-3).

    Checks user-declared transition rules on EVERY actual clock posedge (both primary AND
    derived/ripple clocks), strictly validates rules and initial_states bounds, and only
    reports ok=True when EVERY rule matches and passes (0 failed, 0 unreached).
    """
    if not isinstance(rules, list) or not rules:
        return {"ok": False, "code": "INVALID_RULES", "error": "rules 必须是非空转移规则数组"}
    erc = check_erc(netlist)
    if not erc.get("ok"):
        return {
            "ok": False,
            "code": "ERC_FAILED",
            "error": "网表尚未通过 ERC，无法执行寄存器转移验证",
            "erc_errors": (erc.get("errors") or [])[:8],
        }
    cn = _CompiledNetlist(netlist)
    sim = _Simulator(cn)
    reg_ids = sorted(sim.state.keys())
    if not reg_ids:
        return {"ok": False, "code": "NO_REGISTERS", "error": "当前网表中没有可验证的时序寄存器/计数器"}
    reg_by_upper = {r.upper(): r for r in reg_ids}

    def _reg_mod(cid: str) -> int:
        cname = cn.comp_chips[cid]["name"]
        if cname == "74HC74":
            return 2
        if cname in ("74HC374", "74HC573"):
            return 256
        return 16

    # Strict upfront rule validation (P0-1: zero vacuous/unparseable PASS!)
    norm_rules: list[dict[str, Any]] = []
    for idx_r, r in enumerate(rules):
        if not isinstance(r, dict):
            return {"ok": False, "code": "INVALID_RULES", "error": f"rules[{idx_r}] 必须是对象"}
        raw_t = str(r.get("target") or "").strip()
        canon_t = reg_by_upper.get(raw_t.upper())
        if not canon_t:
            return {
                "ok": False,
                "code": "UNKNOWN_TARGET_REG",
                "error": f"rules[{idx_r}].target '{raw_t}' 不在当前网表寄存器中（可用: {reg_ids}）",
            }
        when_raw = r.get("when") if isinstance(r.get("when"), dict) else {}
        if r.get("when") is not None and not isinstance(r.get("when"), dict):
            return {"ok": False, "code": "INVALID_RULES", "error": f"rules[{idx_r}].when 必须是对象"}
        when_norm: dict[str, Any] = {}
        for wk, wv in when_raw.items():
            cw = reg_by_upper.get(str(wk).strip().upper())
            if not cw:
                return {
                    "ok": False,
                    "code": "UNKNOWN_WHEN_REG",
                    "error": f"rules[{idx_r}].when 引用了不存在的寄存器 '{wk}'（可用: {reg_ids}）",
                }
            cerr = _validate_reg_cond(wv, f"rules[{idx_r}].when.{wk}")
            if cerr:
                return {"ok": False, "code": "INVALID_RULES", "error": cerr}
            when_norm[cw] = wv

        exp_action: str | None = None
        if r.get("expect_action") is not None and str(r.get("expect_action")).strip() != "":
            ea = str(r.get("expect_action")).strip().lower()
            if ea not in _VALID_EXPECT_ACTIONS:
                return {
                    "ok": False,
                    "code": "INVALID_RULES",
                    "error": f"rules[{idx_r}].expect_action 无效: {r.get('expect_action')!r}（可选 {sorted(_VALID_EXPECT_ACTIONS)}）",
                }
            exp_action = ea

        exp_next_raw = r.get("expect_next")
        exp_next_norm: int | str | None = None
        if exp_next_raw is not None:
            mod_t = _reg_mod(canon_t)
            if isinstance(exp_next_raw, bool):
                return {"ok": False, "code": "INVALID_RULES", "error": f"rules[{idx_r}].expect_next 不能是布尔值"}
            if isinstance(exp_next_raw, int):
                if not (0 <= exp_next_raw < mod_t):
                    return {"ok": False, "code": "INVALID_RULES", "error": f"rules[{idx_r}].expect_next={exp_next_raw} 超出 {canon_t} 位宽范围 [0, {mod_t - 1}]"}
                exp_next_norm = exp_next_raw
            elif isinstance(exp_next_raw, str):
                es = exp_next_raw.strip().lower()
                if es in ("+1", "-1", "same"):
                    exp_next_norm = es
                elif es.isdigit() and 0 <= int(es) < mod_t:
                    exp_next_norm = int(es)
                else:
                    return {
                        "ok": False,
                        "code": "INVALID_RULES",
                        "error": f"rules[{idx_r}].expect_next 无法解析: {exp_next_raw!r}（仅支持 0..{mod_t - 1} 整数或 '+1' / '-1' / 'same'）",
                    }
            else:
                return {"ok": False, "code": "INVALID_RULES", "error": f"rules[{idx_r}].expect_next 类型无效: {exp_next_raw!r}"}

        if exp_action is None and exp_next_norm is None:
            return {
                "ok": False,
                "code": "INVALID_RULES",
                "error": f"rules[{idx_r}] 必须至少提供 expect_action 或 expect_next 之一（禁止空断言假通过）",
            }

        check_at = str(r.get("check_at") or "after_settle").strip().lower()
        if check_at not in ("after_settle", "after_edge"):
            return {"ok": False, "code": "INVALID_RULES", "error": f"rules[{idx_r}].check_at 必须是 'after_settle' 或 'after_edge'"}
        norm_rules.append({
            "index": idx_r,
            "name": str(r.get("name") or f"{canon_t}_rule_{idx_r}"),
            "target": canon_t,
            "when": when_norm,
            "expect_action": exp_action,
            "expect_next": exp_next_norm,
            "check_at": check_at,
        })

    # Strict initial_states validation (P0-3: NEVER silently truncate >64 probes, unknown IDs, or out-of-range values!)
    validated_probes: list[dict[str, int]] | None = None
    if initial_states is not None:
        if not isinstance(initial_states, list):
            return {"ok": False, "code": "INVALID_PROBES", "error": "initial_states 必须是对象数组"}
        if len(initial_states) > 64:
            return {
                "ok": False,
                "code": "TOO_MANY_PROBES",
                "error": f"initial_states 最多支持 64 组边界探针，实际提供 {len(initial_states)} 组（拒绝静默截断）",
            }
        validated_probes = []
        for p_idx, st_map in enumerate(initial_states):
            if not isinstance(st_map, dict) or not st_map:
                return {"ok": False, "code": "INVALID_PROBES", "error": f"initial_states[{p_idx}] 必须是非空寄存器初态映射"}
            clean_st: dict[str, int] = {}
            for k, v in st_map.items():
                ck = reg_by_upper.get(str(k).strip().upper())
                if ck is None:
                    return {
                        "ok": False,
                        "code": "UNKNOWN_PROBE_REG",
                        "error": f"initial_states[{p_idx}] 包含不存在的寄存器 '{k}'（可用: {reg_ids}）",
                    }
                if isinstance(v, bool) or not isinstance(v, int):
                    return {"ok": False, "code": "INVALID_PROBE_VALUE", "error": f"initial_states[{p_idx}].{k} 必须是整数"}
                mod_k = _reg_mod(ck)
                if not (0 <= v < mod_k):
                    return {
                        "ok": False,
                        "code": "INVALID_PROBE_VALUE",
                        "error": f"initial_states[{p_idx}].{k}={v} 超出 {ck} 合法范围 [0, {mod_k - 1}]",
                    }
                clean_st[ck] = v
            validated_probes.append(clean_st)

    clock_names = [inp["name"] for inp in cn.netlist["inputs"] if inp["kind"] == "clock"]
    reset_n_names = [inp["name"] for inp in cn.netlist["inputs"] if inp["kind"] == "reset_n"]
    reset_p_names = [inp["name"] for inp in cn.netlist["inputs"] if inp["kind"] == "reset"]
    base_in: dict[str, int] = {inp["name"]: int(inp["default"]) for inp in cn.netlist["inputs"]}
    for rn in reset_n_names:
        base_in[rn] = 1
    for rp in reset_p_names:
        base_in[rp] = 0
    for ck in clock_names:
        base_in[ck] = 0
    if isinstance(inputs, dict):
        for k, v in inputs.items():
            if k in base_in:
                base_in[k] = 1 if int(v) else 0

    def _reg_int_map() -> dict[str, int | None]:
        out_m: dict[str, int | None] = {}
        for cid in reg_ids:
            cname = cn.comp_chips[cid]["name"]
            if cname == "74HC74":
                qv = sim.state[cid]["q"]
                out_m[cid] = int(qv) if qv in (0, 1) else None
            else:
                out_m[cid] = _bits_to_int(sim.state[cid]["bits"])
        return out_m

    rule_stats = [
        {"matched_edges": 0, "passed_edges": 0, "failed_edges": 0, "first_counterexample": None}
        for _ in norm_rules
    ]
    probe_overwrites: list[dict[str, Any]] = []

    def _evaluate_edge_batch(
        label: Any,
        before_regs: dict[str, int | None],
        fired_targets: dict[str, dict[str, Any]],
        after_edge_regs: dict[str, int | None],
        after_settle_regs: dict[str, int | None],
    ) -> None:
        for r_idx, rule in enumerate(norm_rules):
            t_cid = rule["target"]
            if t_cid not in fired_targets:
                continue
            if not all(_match_reg_cond(before_regs.get(wk), wv) for wk, wv in rule["when"].items()):
                continue
            st = rule_stats[r_idx]
            st["matched_edges"] += 1
            cname = cn.comp_chips[t_cid]["name"]
            snap_t = fired_targets[t_cid]
            act, win_pin = _classify_edge_action(cname, snap_t)
            b_val = before_regs.get(t_cid)
            ae_val = after_edge_regs.get(t_cid)
            as_val = after_settle_regs.get(t_cid)
            obs_val = ae_val if rule["check_at"] == "after_edge" else as_val
            same_phase_reload = (ae_val is not None and as_val is not None and ae_val != as_val)

            ok_r = True
            fail_reason = ""
            if rule["expect_action"] and act != rule["expect_action"]:
                ok_r = False
                fail_reason = f"期望动作 {rule['expect_action']}，实际为 {act}（主导控制脚 {win_pin}）"
            exp_next = rule["expect_next"]
            if ok_r and exp_next is not None:
                mod_n = _reg_mod(t_cid)
                exp_int: int | None = None
                if isinstance(exp_next, int):
                    exp_int = exp_next
                elif isinstance(exp_next, str):
                    if b_val is None:
                        ok_r = False
                        fail_reason = f"时钟沿前 {t_cid} 为未知态 X，无法验证相对转移 '{exp_next}'"
                    elif exp_next == "+1":
                        exp_int = (b_val + 1) % mod_n
                    elif exp_next == "-1":
                        exp_int = (b_val - 1) % mod_n
                    elif exp_next == "same":
                        exp_int = b_val
                if ok_r and exp_int is not None and obs_val != exp_int:
                    ok_r = False
                    extra_async = f"（上升沿后曾短暂变为 {ae_val}，随后被同拍异步置数/清零改回 {as_val}）" if same_phase_reload else ""
                    fail_reason = f"期望下态({rule['check_at']})={exp_int}，实际={obs_val}{extra_async}"

            if ok_r:
                st["passed_edges"] += 1
            else:
                st["failed_edges"] += 1
                if st["first_counterexample"] is None:
                    ctrl_brief = {k: v for k, v in snap_t.items() if k != "D"}
                    st["first_counterexample"] = {
                        "probe": label,
                        "before_regs": before_regs,
                        "edge_controls": ctrl_brief,
                        "actual_action": act,
                        "after_edge_val": ae_val,
                        "after_settle_val": as_val,
                        "same_phase_async_reload": same_phase_reload,
                        "reason": fail_reason,
                        "driver_trace": _trace_pin_upstream(cn, t_cid, win_pin),
                    }

    def _fire_step_and_eval(in_vec: dict[str, int], label: Any) -> bool:
        """Detect posedges on current phase, apply updates, settle, and evaluate rules for EVERY fired register (primary or ripple!)."""
        before_regs = _reg_int_map()
        pre_snaps = sim._snapshot_seq_inputs()
        sim._settle_comb(in_vec)
        pending = []
        fired_targets: dict[str, dict[str, Any]] = {}
        for cid in reg_ids:
            cname = cn.comp_chips[cid]["name"]
            if cname == "74HC573":
                continue
            cur_clk = sim._pin_v(cid, "CLK")
            prv_clk = sim.prev_clk.get(cid, 0)
            if prv_clk == 0 and cur_clk == 1 and cid in pre_snaps:
                pending.append((cid, cname, pre_snaps[cid]))
                fired_targets[cid] = pre_snaps[cid]
        sim._capture_clk_levels()
        if not pending:
            return False
        sim._apply_posedge_updates(pending)
        after_edge_regs = _reg_int_map()
        sim.settle(in_vec)
        after_settle_regs = _reg_int_map()
        _evaluate_edge_batch(label, before_regs, fired_targets, after_edge_regs, after_settle_regs)
        return True

    def _probe_one_cycle(label: Any) -> None:
        in_hi = dict(base_in)
        for ck in clock_names:
            in_hi[ck] = 1
        # Primary rising edge + up to 8 derived/ripple clock propagation steps (P0-2!)
        for hop in range(9):
            hop_lbl = label if hop == 0 else f"{label}:ripple#{hop}"
            if not _fire_step_and_eval(in_hi, hop_lbl):
                break
        # Return clock low (and evaluate any falling-edge-inverted ripple clocks!)
        in_lo = dict(base_in)
        for ck in clock_names:
            in_lo[ck] = 0
        for hop in range(9):
            hop_lbl = f"{label}:low" if hop == 0 else f"{label}:low_ripple#{hop}"
            if not _fire_step_and_eval(in_lo, hop_lbl):
                break
        sim.settle(in_lo)
        sim._capture_clk_levels()

    if validated_probes is not None and validated_probes:
        for p_idx, st_map in enumerate(validated_probes):
            sim.init_state()
            for ck, iv in st_map.items():
                cname = cn.comp_chips[ck]["name"]
                if cname == "74HC74":
                    sim.state[ck]["q"] = iv & 1
                elif cname in ("74HC161", "74HC191", "74HC194"):
                    sim.state[ck]["bits"] = _int_to_bits(iv & 0xF, 4)
                else:
                    sim.state[ck]["bits"] = _int_to_bits(iv & 0xFF, 8)
            sim.settle(base_in)
            sim._capture_clk_levels()
            settled_pre = _reg_int_map()
            diffs = {ck: {"requested": iv, "actual_after_settle": settled_pre.get(ck)} for ck, iv in st_map.items() if settled_pre.get(ck) != iv}
            if diffs:
                probe_overwrites.append({"probe": f"probe#{p_idx}", "async_overwrote": diffs})
            _probe_one_cycle(f"probe#{p_idx}")
    else:
        sim.init_state()
        for _ in range(max(0, min(16, int(reset_cycles)))):
            rst_in = dict(base_in)
            for rn in reset_n_names:
                rst_in[rn] = 0
            for rp in reset_p_names:
                rst_in[rp] = 1
            sim.settle(rst_in)
            sim._capture_clk_levels()
        sim.settle(base_in)
        sim._capture_clk_levels()
        for cyc in range(max(1, min(1024, int(cycles)))):
            _probe_one_cycle(f"cycle#{cyc}")

    results_out: list[dict[str, Any]] = []
    passed_rules = 0
    failed_rules = 0
    unreached_rules = 0
    for r_idx, rule in enumerate(norm_rules):
        st = rule_stats[r_idx]
        if st["matched_edges"] == 0:
            status_r = "UNREACHED"
            unreached_rules += 1
        elif st["failed_edges"] == 0:
            status_r = "PASS"
            passed_rules += 1
        else:
            status_r = "FAIL"
            failed_rules += 1
        rec: dict[str, Any] = {
            "name": rule["name"],
            "target": rule["target"],
            "status": status_r,
            "matched_edges": st["matched_edges"],
            "passed_edges": st["passed_edges"],
            "failed_edges": st["failed_edges"],
        }
        if st["first_counterexample"] is not None:
            rec["first_counterexample"] = st["first_counterexample"]
        results_out.append(rec)

    # P0-2: ok=True ONLY when ALL rules matched and passed (0 failed, 0 unreached)!
    overall_ok = (failed_rules == 0 and unreached_rules == 0 and passed_rules == len(norm_rules))
    out_res: dict[str, Any] = {
        "ok": overall_ok,
        "status": "FAIL" if failed_rules > 0 else ("PASS" if overall_ok else "INCONCLUSIVE"),
        "passed_rules": passed_rules,
        "failed_rules": failed_rules,
        "unreached_rules": unreached_rules,
        "results": results_out,
        "hint": (
            "存在 UNREACHED 规则（尚未全部验证通过，ok=false），可传入 initial_states（最多 64 组）直接探测该边界态！"
            if unreached_rules > 0
            else "已按真实硬件优先级与同拍异步稳态完成全部寄存器转移校验。"
        ),
    }
    if probe_overwrites:
        out_res["probe_async_overwrites"] = probe_overwrites[:8]
    return out_res


__all__ = [
    "SEQ_CHIPS",
    "EDGE_SEQ_CHIPS",
    "OPEN_DRAIN_CHIPS",
    "TRISTATE_CHIPS",
    "BUILTIN_SIM_CHIPS",
    "check_erc",
    "check_comb_oscillation",
    "check_inventory",
    "simulate_netlist",
    "prepare_subcircuit",
    "simulate_subcircuit",
    "summarize_netlist_semantics",
    "verify_register_transitions",
    "export_wiring",
]
