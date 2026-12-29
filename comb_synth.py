"""Offline inventory-aware combinational logic synthesizer & gate-unit allocator (100% Python stdlib).

Pure general-purpose EDA technology mapping:
  1. Enforces strict, unambiguous Boolean specs: either physical `expr` OR logical `predicate + active_level`
     (never silently ignoring polarity/domain parameters).
  2. Supports up to 12 signals in `input_map` while enforcing <= 6 support variables per individual output.
  3. Runs exact Quine-McCluskey minimization in both polarities (plus 2/3-input XOR/XNOR detection).
  4. Performs conservative recursive dead-gate reclamation on driver replacement (and optional full dead-gate
     reclamation) plus safe cross-call structural reuse of existing inverters & commutative gates.
  5. Maps onto real available totem-pole gate chips in the current session inventory (reusing free units of
     existing physical packages first; strictly respecting package caps; trying bounded output orderings).
  6. Exhaustively verifies every synthesized output end-to-end (including any reused existing gates) with
     `simulator.simulate_netlist` BEFORE returning, reporting exact enumerated/compared/don't-care counts.
"""

from __future__ import annotations

import copy
import itertools
import re
from typing import Any

import chips as chips_mod
import logic_verifier as lv
import netlist_analysis as na_mod
import simulator as sim_mod

MAX_SYNTH_VARS = 6
MAX_INPUT_MAP_VARS = 12
MAX_SYNTH_OUTPUTS = 8

# Totem-pole combinational gates supported for technology mapping (shared with netlist_analysis)
_GATE_SPECS: dict[str, dict[str, Any]] = dict(na_mod.PURE_TOTEM_GATES)

_PKG_BASE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*?)([A-Fa-f])$")
_EXPR_FORBIDDEN_FIELDS = ("active_level", "bus", "bit_order", "domain", "use_outside_domain_as_dont_care")


def _extract_package_and_unit(comp: dict[str, Any], chip_def: dict[str, Any]) -> tuple[str, str]:
    """Share simulator/chips authoritative split_comp_id() so physical package counting matches check_inventory() 100%."""
    return na_mod.extract_package_and_unit(comp, chip_def)


class _GateAllocator:
    """Tracks free units in existing packages plus remaining inventory budget for new packages."""

    def __init__(
        self,
        existing_components: list[dict[str, Any]],
        inventory_limits: dict[str, int | None],
        existing_nets: set[str],
    ) -> None:
        self.existing_ids: set[str] = {str(c.get("id") or "") for c in existing_components if isinstance(c, dict)}
        self.existing_ids_upper: set[str] = {x.upper() for x in self.existing_ids}
        self.existing_nets_upper: set[str] = {x.upper() for x in existing_nets}
        self.inventory_limits = dict(inventory_limits)

        # chip -> {pkg_base: set(used_units)}
        self.pkg_used_units: dict[str, dict[str, set[str]]] = {}
        self.used_pkg_bases_upper: set[str] = set()
        for comp in existing_components:
            if not isinstance(comp, dict):
                continue
            ch = chips_mod.get_chip(str(comp.get("chip") or ""))
            if not ch:
                continue
            cname = str(ch.get("name") or "")
            pkg, unit = _extract_package_and_unit(comp, ch)
            self.pkg_used_units.setdefault(cname, {}).setdefault(pkg, set()).add(unit)
            self.used_pkg_bases_upper.add(pkg.upper())

        self.added_components: list[dict[str, Any]] = []
        self.new_packages_opened: dict[str, int] = {}
        self._net_counter = 0
        self._pkg_counter = 1

    def clone(self) -> "_GateAllocator":
        cp = _GateAllocator([], self.inventory_limits, set())
        cp.existing_ids = set(self.existing_ids)
        cp.existing_ids_upper = set(self.existing_ids_upper)
        cp.existing_nets_upper = set(self.existing_nets_upper)
        cp.pkg_used_units = {
            ch: {pkg: set(us) for pkg, us in pkgs.items()}
            for ch, pkgs in self.pkg_used_units.items()
        }
        cp.used_pkg_bases_upper = set(self.used_pkg_bases_upper)
        cp.added_components = copy.deepcopy(self.added_components)
        cp.new_packages_opened = dict(self.new_packages_opened)
        cp._net_counter = self._net_counter
        cp._pkg_counter = self._pkg_counter
        return cp

    def remaining_units(self, chip_name: str) -> tuple[int, int]:
        """Return (free_units_in_existing_pkgs, remaining_new_packages_allowed; 999 if unlimited)."""
        ch = chips_mod.get_chip(chip_name)
        if not ch:
            return 0, 0
        all_units = list((ch.get("units") or {}).keys())
        pkgs = self.pkg_used_units.get(chip_name) or {}
        free_in_existing = sum(max(0, len(all_units) - len(used)) for used in pkgs.values())
        lim = self.inventory_limits.get(chip_name)
        if lim is None:
            rem_pkgs = 999
        else:
            rem_pkgs = max(0, int(lim) - len(pkgs))
        return free_in_existing, rem_pkgs

    def can_alloc(self, chip_name: str) -> bool:
        free_ex, rem_pkgs = self.remaining_units(chip_name)
        return free_ex > 0 or rem_pkgs > 0

    def alloc_unit(self, chip_name: str, label: str = "") -> dict[str, Any] | None:
        ch = chips_mod.get_chip(chip_name)
        if not ch:
            return None
        all_units = list((ch.get("units") or {}).keys())
        pkgs = self.pkg_used_units.setdefault(chip_name, {})

        # 1. Reuse free unit in an existing physical package first (0 new packages!)
        for pkg_base in sorted(pkgs.keys()):
            used = pkgs[pkg_base]
            for u in all_units:
                if u not in used:
                    cid = f"{pkg_base}{u}" if len(all_units) > 1 else pkg_base
                    if len(all_units) > 1:
                        # Ensure split_comp_id(cid) resolves back to the EXACT same physical package!
                        sp_pkg, sp_u = chips_mod.split_comp_id(cid)
                        if sp_pkg != pkg_base or sp_u != u:
                            continue
                    if cid.upper() in self.existing_ids_upper:
                        continue
                    used.add(u)
                    self.existing_ids.add(cid)
                    self.existing_ids_upper.add(cid.upper())
                    comp = {"id": cid, "chip": chip_name, "unit": u, "label": label, "value": ""}
                    self.added_components.append(comp)
                    return comp

        # 2. Open a new physical package if within inventory limit
        lim = self.inventory_limits.get(chip_name)
        if lim is not None and len(pkgs) >= int(lim):
            return None

        while True:
            cand_base = f"SG{self._pkg_counter}"
            self._pkg_counter += 1
            if cand_base.upper() in self.used_pkg_bases_upper:
                continue
            if any(f"{cand_base}{u}".upper() in self.existing_ids_upper for u in all_units):
                continue
            break

        first_u = all_units[0]
        cid = f"{cand_base}{first_u}" if len(all_units) > 1 else cand_base
        pkgs[cand_base] = {first_u}
        self.used_pkg_bases_upper.add(cand_base.upper())
        self.existing_ids.add(cid)
        self.existing_ids_upper.add(cid.upper())
        self.new_packages_opened[chip_name] = self.new_packages_opened.get(chip_name, 0) + 1
        comp = {"id": cid, "chip": chip_name, "unit": first_u, "label": label, "value": ""}
        self.added_components.append(comp)
        return comp

    def fresh_net(self, hint: str) -> str:
        clean = re.sub(r"[^A-Za-z0-9_]+", "_", str(hint or "N")).strip("_")[:24] or "N"
        while True:
            self._net_counter += 1
            nm = f"SYN_{clean}_{self._net_counter}"
            if nm.upper() not in self.existing_nets_upper:
                self.existing_nets_upper.add(nm.upper())
                return nm

    def total_new_packages(self) -> int:
        return sum(self.new_packages_opened.values())

    def resource_snapshot(self) -> dict[str, dict[str, int]]:
        return {
            ch: {
                "free_units_in_existing": self.remaining_units(ch)[0],
                "remaining_new_packages": self.remaining_units(ch)[1],
            }
            for ch in _GATE_SPECS
            if self.remaining_units(ch)[0] > 0 or self.remaining_units(ch)[1] > 0
        }


class _NetBuilder:
    """Builds gate instances and net connections against a _GateAllocator with CSE & safe cross-call reuse."""

    def __init__(
        self,
        alloc: _GateAllocator,
        var_to_net: dict[str, str],
        *,
        existing_logic_index: dict[str, Any] | None = None,
    ) -> None:
        self.alloc = alloc
        self.var_to_net = dict(var_to_net)
        self.net_nodes: dict[str, list[str]] = {}
        self.inv_cache: dict[str, str] = {}     # src_net -> inverted_net
        self.gate_cache: dict[tuple[str, tuple[str, ...]], str] = {}
        self.existing_inv_index: dict[str, dict[str, Any]] = dict((existing_logic_index or {}).get("inv_by_net") or {})
        self.existing_gate_index: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = dict(
            (existing_logic_index or {}).get("gate_by_key") or {}
        )
        # Track nets defined strictly within var_to_net + reused existing gates + newly emitted gates
        # so end-to-end verification can simulate through every reused gate without assuming unverified inputs!
        self.known_sub_nets: set[str] = set(var_to_net.values()) | {"VCC", "GND"}
        self.reused_entries: dict[str, dict[str, Any]] = {}  # comp_id -> logic_index entry

    def clone_with(self, new_alloc: _GateAllocator) -> "_NetBuilder":
        nb = _NetBuilder(new_alloc, self.var_to_net)
        nb.net_nodes = copy.deepcopy(self.net_nodes)
        nb.inv_cache = dict(self.inv_cache)
        nb.gate_cache = dict(self.gate_cache)
        nb.existing_inv_index = self.existing_inv_index
        nb.existing_gate_index = self.existing_gate_index
        nb.known_sub_nets = set(self.known_sub_nets)
        nb.reused_entries = dict(self.reused_entries)
        return nb

    def _add_node(self, net_name: str, node: str) -> None:
        lst = self.net_nodes.setdefault(net_name, [])
        if node not in lst:
            lst.append(node)

    def _try_reuse_existing(self, entry: dict[str, Any] | None) -> str | None:
        if not entry:
            return None
        in_map = entry.get("in_map") or {}
        if not in_map:
            return None
        # Only reuse if ALL inputs of the existing gate are already grounded in known_sub_nets (prevents loops & unverified deps)
        if any(nm not in self.known_sub_nets for nm in in_map.values()):
            return None
        out_nm = str(entry.get("out_net") or "")
        cid = str(entry.get("comp_id") or "")
        if not out_nm or not cid:
            return None
        self.reused_entries[cid] = entry
        self.known_sub_nets.add(out_nm)
        return out_nm

    def _emit_gate(
        self,
        chip_name: str,
        input_nets: list[str],
        out_net: str | None = None,
        label: str = "",
    ) -> str | None:
        spec = _GATE_SPECS[chip_name]
        in_pins = spec["in_pins"]
        out_pin = spec["out_pin"]
        if len(input_nets) > len(in_pins):
            return None
        comp = self.alloc.alloc_unit(chip_name, label=label)
        if comp is None:
            return None
        cid = comp["id"]
        target_out = out_net or self.alloc.fresh_net(label or spec["kind"])
        for idx, pin_nm in enumerate(in_pins):
            if idx < len(input_nets):
                src = input_nets[idx]
            else:
                # Pad unused inputs safely: VCC for NAND/AND, GND for OR/XOR
                src = "VCC" if spec["kind"] in ("NAND", "AND") else "GND"
            self._add_node(src, f"{cid}.{pin_nm}")
        self._add_node(target_out, f"{cid}.{out_pin}")
        self.known_sub_nets.add(target_out)
        return target_out

    def make_not(self, src_net: str, out_net: str | None = None, label: str = "INV") -> str | None:
        if src_net == "VCC":
            return "GND" if out_net is None else None
        if src_net == "GND":
            return "VCC" if out_net is None else None
        if out_net is None:
            if src_net in self.inv_cache:
                return self.inv_cache[src_net]
            reused = self._try_reuse_existing(self.existing_inv_index.get(src_net))
            if reused is not None:
                self.inv_cache[src_net] = reused
                return reused
        # Prefer dedicated 74HC04, then free units in already-placed NAND/XOR packages, then new packages
        candidates = (
            ("74HC04", [src_net]),
            ("74HC00", [src_net, src_net]),
            ("74HC10", [src_net, src_net, "VCC"]),
            ("74HC20", [src_net, src_net, "VCC", "VCC"]),
            ("74HC86", [src_net, "VCC"]),
        )

        def _inv_priority(item: tuple[str, list[str]]) -> tuple[int, int]:
            ch = item[0]
            free_ex, rem_pk = self.alloc.remaining_units(ch)
            base_ord = {"74HC04": 0, "74HC00": 1, "74HC10": 2, "74HC20": 3, "74HC86": 4}[ch]
            if ch == "74HC04" and (free_ex > 0 or rem_pk > 0):
                return (0 if free_ex > 0 else 1, 0)
            if free_ex > 0:
                return (0, base_ord)
            if rem_pk > 0:
                return (2, base_ord)
            return (3, base_ord)

        res = None
        for ch, ins in sorted(candidates, key=_inv_priority):
            if self.alloc.can_alloc(ch):
                res = self._emit_gate(ch, ins, out_net=out_net, label=label)
                if res is not None:
                    break
        if res is not None and out_net is None:
            self.inv_cache[src_net] = res
        return res

    def make_nand(self, inputs: list[str], out_net: str | None = None, label: str = "NAND") -> str | None:
        eff = [x for x in inputs if x != "VCC"]
        if any(x == "GND" for x in eff):
            return "VCC" if out_net is None else None
        eff = list(dict.fromkeys(eff))
        if not eff:
            return "GND" if out_net is None else None
        if len(eff) == 1:
            return self.make_not(eff[0], out_net=out_net, label=label)
        cache_key = ("NAND", tuple(sorted(eff)))
        if out_net is None:
            if cache_key in self.gate_cache:
                return self.gate_cache[cache_key]
            reused = self._try_reuse_existing(self.existing_gate_index.get(cache_key))
            if reused is not None:
                self.gate_cache[cache_key] = reused
                return reused

        k = len(eff)
        cand_chips: list[str] = []
        if k == 2:
            cand_chips = ["74HC00", "74HC10", "74HC20"]
        elif k == 3:
            cand_chips = ["74HC10", "74HC20"]
        elif k == 4:
            cand_chips = ["74HC20"]

        def _chip_priority(cn: str) -> tuple[int, int]:
            free_ex, rem_pk = self.alloc.remaining_units(cn)
            if free_ex > 0:
                return (0, _GATE_SPECS[cn]["arity"])
            if rem_pk > 0:
                return (1, _GATE_SPECS[cn]["arity"])
            return (2, 99)

        for cn in sorted(cand_chips, key=_chip_priority):
            if self.alloc.can_alloc(cn):
                res = self._emit_gate(cn, eff, out_net=out_net, label=label)
                if res is not None:
                    if out_net is None:
                        self.gate_cache[cache_key] = res
                    return res

        if k == 2:
            if self.alloc.can_alloc("74HC08"):
                and_net = self._emit_gate("74HC08", eff, label=f"{label}_A")
                if and_net is None:
                    return None
                res = self.make_not(and_net, out_net=out_net, label=label)
                if res is not None and out_net is None:
                    self.gate_cache[cache_key] = res
                return res
            return None

        mid = max(2, k // 2)
        left = self.make_and(eff[:mid], label=f"{label}_L")
        right = self.make_and(eff[mid:], label=f"{label}_R") if (k - mid) >= 2 else eff[mid]
        if left is None or right is None:
            return None
        res = self.make_nand([left, right], out_net=out_net, label=label)
        if res is not None and out_net is None:
            self.gate_cache[cache_key] = res
        return res

    def make_and(self, inputs: list[str], out_net: str | None = None, label: str = "AND") -> str | None:
        eff = [x for x in inputs if x != "VCC"]
        if any(x == "GND" for x in eff):
            return "GND" if out_net is None else None
        eff = list(dict.fromkeys(eff))
        if not eff:
            return "VCC" if out_net is None else None
        if len(eff) == 1:
            return eff[0] if out_net is None else None
        cache_key = ("AND", tuple(sorted(eff)))
        if out_net is None:
            if cache_key in self.gate_cache:
                return self.gate_cache[cache_key]
            reused = self._try_reuse_existing(self.existing_gate_index.get(cache_key))
            if reused is not None:
                self.gate_cache[cache_key] = reused
                return reused

        if len(eff) == 2 and self.alloc.can_alloc("74HC08"):
            res = self._emit_gate("74HC08", eff, out_net=out_net, label=label)
            if res is not None:
                if out_net is None:
                    self.gate_cache[cache_key] = res
                return res
        n_net = self.make_nand(eff, label=f"{label}_N")
        if n_net is None:
            return None
        res = self.make_not(n_net, out_net=out_net, label=label)
        if res is not None and out_net is None:
            self.gate_cache[cache_key] = res
        return res

    def make_or(self, inputs: list[str], out_net: str | None = None, label: str = "OR") -> str | None:
        eff = [x for x in inputs if x != "GND"]
        if any(x == "VCC" for x in eff):
            return "VCC" if out_net is None else None
        eff = list(dict.fromkeys(eff))
        if not eff:
            return "GND" if out_net is None else None
        if len(eff) == 1:
            return eff[0] if out_net is None else None
        cache_key = ("OR", tuple(sorted(eff)))
        if out_net is None:
            if cache_key in self.gate_cache:
                return self.gate_cache[cache_key]
            reused = self._try_reuse_existing(self.existing_gate_index.get(cache_key))
            if reused is not None:
                self.gate_cache[cache_key] = reused
                return reused
        if len(eff) == 2 and self.alloc.can_alloc("74HC32"):
            return self._emit_gate("74HC32", eff, out_net=out_net, label=label)
        invs: list[str] = []
        for x in eff:
            ix = self.make_not(x, label=f"{label}_I")
            if ix is None:
                return None
            invs.append(ix)
        return self.make_nand(invs, out_net=out_net, label=label)

    def make_xor(self, inputs: list[str], out_net: str | None = None, label: str = "XOR") -> str | None:
        if len(inputs) < 2 or not self.alloc.can_alloc("74HC86"):
            return None
        cur = inputs[0]
        for idx in range(1, len(inputs)):
            is_last = idx == len(inputs) - 1
            nxt = self._emit_gate(
                "74HC86",
                [cur, inputs[idx]],
                out_net=(out_net if is_last else None),
                label=label,
            )
            if nxt is None:
                return None
            cur = nxt
        return cur

    def literal_net(self, var_name: str, bit_char: str) -> str | None:
        base_net = self.var_to_net[var_name]
        if bit_char == "1":
            return base_net
        return self.make_not(base_net, label=f"INV_{var_name}")


def _detect_parity_spec(n: int, ones: list[int], dcs: list[int]) -> tuple[list[int], int] | None:
    """Check if (ones, dcs) over n vars equals XOR(subset) ^ invert_bit (for subset size 2 or 3)."""
    if n < 2 or n > MAX_SYNTH_VARS:
        return None
    one_set = set(ones)
    dc_set = set(dcs)
    for k in (2, 3):
        if k > n:
            continue
        for cols in itertools.combinations(range(n), k):
            for inv_bit in (0, 1):
                ok = True
                for s in range(1 << n):
                    if s in dc_set:
                        continue
                    parity = inv_bit
                    for c in cols:
                        parity ^= (s >> (n - 1 - c)) & 1
                    if (s in one_set) != bool(parity):
                        ok = False
                        break
                if ok:
                    return list(cols), inv_bit
    return None


def _realize_single_output(
    builder: _NetBuilder,
    var_order: list[str],
    ones: list[int],
    dcs: list[int],
    out_net: str,
    strategy: str,
) -> bool:
    """Synthesize one Boolean function onto `builder` targeting `out_net` using `strategy`."""
    n = len(var_order)
    one_set = set(ones)
    dc_set = set(dcs)
    care_states = [s for s in range(1 << n) if s not in dc_set]
    if not care_states:
        return False

    if all(s in one_set for s in care_states) or all(s not in one_set for s in care_states):
        return False

    if strategy == "xor":
        par = _detect_parity_spec(n, ones, dcs)
        if par is None:
            return False
        cols, inv_bit = par
        in_nets = [builder.var_to_net[var_order[c]] for c in cols]
        if inv_bit == 0:
            return builder.make_xor(in_nets, out_net=out_net, label=out_net[:10]) is not None
        x_net = builder.make_xor(in_nets, label=f"{out_net[:8]}_X")
        if x_net is None:
            return False
        return builder.make_not(x_net, out_net=out_net, label=out_net[:10]) is not None

    if strategy == "inv_sop":
        zeros = [s for s in range(1 << n) if s not in one_set and s not in dc_set]
        imps = lv._qm_minimize(n, zeros, list(dc_set))
        if not imps:
            return False
        if len(imps) == 1:
            lits: list[str] = []
            for idx, ch in enumerate(imps[0]):
                if ch != "-":
                    ln = builder.literal_net(var_order[idx], ch)
                    if ln is None:
                        return False
                    lits.append(ln)
            if len(lits) == 1:
                return builder.make_not(lits[0], out_net=out_net, label=out_net[:10]) is not None
            return builder.make_nand(lits, out_net=out_net, label=out_net[:10]) is not None
        term_nands: list[str] = []
        for t_idx, pat in enumerate(imps):
            lits = []
            for idx, ch in enumerate(pat):
                if ch != "-":
                    ln = builder.literal_net(var_order[idx], ch)
                    if ln is None:
                        return False
                    lits.append(ln)
            if not lits:
                return False
            if len(lits) == 1:
                tn = builder.make_not(lits[0], label=f"{out_net[:6]}_T{t_idx}")
            else:
                tn = builder.make_nand(lits, label=f"{out_net[:6]}_T{t_idx}")
            if tn is None:
                return False
            term_nands.append(tn)
        or_net = builder.make_nand(term_nands, label=f"{out_net[:6]}_OR")
        if or_net is None:
            return False
        return builder.make_not(or_net, out_net=out_net, label=out_net[:10]) is not None

    if strategy == "sop_nand":
        imps = lv._qm_minimize(n, list(one_set), list(dc_set))
        if not imps:
            return False
        if len(imps) == 1:
            lits = []
            for idx, ch in enumerate(imps[0]):
                if ch != "-":
                    ln = builder.literal_net(var_order[idx], ch)
                    if ln is None:
                        return False
                    lits.append(ln)
            if len(lits) == 1:
                if imps[0].count("0") == 1:
                    var_i = imps[0].index("0")
                    return builder.make_not(builder.var_to_net[var_order[var_i]], out_net=out_net, label=out_net[:10]) is not None
                return False
            return builder.make_and(lits, out_net=out_net, label=out_net[:10]) is not None
        term_nands = []
        for t_idx, pat in enumerate(imps):
            lits = []
            for idx, ch in enumerate(pat):
                if ch != "-":
                    ln = builder.literal_net(var_order[idx], ch)
                    if ln is None:
                        return False
                    lits.append(ln)
            if not lits:
                return False
            if len(lits) == 1:
                tn = builder.make_not(lits[0], label=f"{out_net[:6]}_P{t_idx}")
            else:
                tn = builder.make_nand(lits, label=f"{out_net[:6]}_P{t_idx}")
            if tn is None:
                return False
            term_nands.append(tn)
        return builder.make_nand(term_nands, out_net=out_net, label=out_net[:10]) is not None

    return False


def _verify_single_output_cone(
    support_vars: list[str],
    var_to_net: dict[str, str],
    all_components: list[dict[str, Any]],
    all_net_nodes: dict[str, list[str]],
    out_net: str,
    ones: list[int],
    dcs: list[int],
) -> tuple[bool, str, dict[str, int]]:
    """Exhaustively simulate the exact cone driving `out_net` over its `support_vars` (including reused gates)."""
    in_nets = [var_to_net[v] for v in support_vars]
    in_net_set = set(in_nets) | {"VCC", "GND"}

    # Extract only the backward-reachable gates driving `out_net` so unrelated outputs/inputs don't pollute truth table
    comps_by_id = {str(c["id"]): c for c in all_components}
    net_driver_cid: dict[str, str] = {}
    comp_in_nets: dict[str, list[str]] = {cid: [] for cid in comps_by_id}
    for nm, nodes in all_net_nodes.items():
        for nd in nodes:
            if "." not in nd:
                continue
            cid, pn = nd.split(".", 1)
            comp = comps_by_id.get(cid)
            if not comp:
                continue
            pi = chips_mod.resolve_pin(comp, pn)
            if not pi:
                continue
            if pi.get("dir") == "out":
                net_driver_cid[nm] = cid
            else:
                comp_in_nets[cid].append(nm)

    cone_cids: set[str] = set()
    cone_nets: set[str] = {out_net}
    q = [out_net]
    while q:
        nm = q.pop()
        if nm in in_net_set:
            continue
        dcid = net_driver_cid.get(nm)
        if dcid and dcid not in cone_cids:
            cone_cids.add(dcid)
            for inm in comp_in_nets.get(dcid, ()):
                if inm not in cone_nets:
                    cone_nets.add(inm)
                    q.append(inm)

    sub_comps = [copy.deepcopy(comps_by_id[cid]) for cid in sorted(cone_cids)]
    sim_inputs = [{"name": nm, "kind": "signal", "default": 0} for nm in in_nets]
    sim_outputs = [{"name": out_net, "net": out_net}]

    nets_list: list[dict[str, Any]] = []
    seen_nets: set[str] = set()
    for nm in sorted(cone_nets | set(in_nets)):
        raw_nodes = all_net_nodes.get(nm) or []
        kept_nodes: list[str] = []
        for nd in raw_nodes:
            if "." in nd:
                cid = nd.split(".", 1)[0]
                if cid in cone_cids:
                    kept_nodes.append(nd)
            elif nd in ("VCC", "GND") or nd in in_nets:
                kept_nodes.append(nd)
        clean_nodes = list(dict.fromkeys(kept_nodes))
        if nm in in_nets and nm not in clean_nodes:
            clean_nodes.insert(0, nm)
        if nm in ("VCC", "GND") and nm not in clean_nodes:
            clean_nodes.insert(0, nm)
        if clean_nodes:
            nets_list.append({"name": nm, "nodes": clean_nodes})
            seen_nets.add(nm)
    for nm in in_nets:
        if nm not in seen_nets:
            nets_list.append({"name": nm, "nodes": [nm]})

    sub_nl = {
        "title": f"synthesized_comb_verify_{out_net}",
        "components": sub_comps,
        "inputs": sim_inputs,
        "outputs": sim_outputs,
        "nets": nets_list,
    }
    res = sim_mod.simulate_netlist(sub_nl, mode="combinational")
    enumerated = 1 << len(support_vars)
    if not res.get("ok"):
        return (
            False,
            f"综合子电路({out_net})仿真校验未通过: {res.get('error') or res.get('erc', {}).get('errors', [])[:2]}",
            {"enumerated_cases": enumerated, "compared_cases": 0, "dont_care_cases": len(set(dcs))},
        )
    tt = res.get("truth_table") or []
    if len(tt) != enumerated:
        return (
            False,
            f"综合真值表({out_net})行数不匹配: {len(tt)} != {enumerated}",
            {"enumerated_cases": enumerated, "compared_cases": 0, "dont_care_cases": len(set(dcs))},
        )

    row_by_int: dict[int, dict[str, Any]] = {}
    for row in tt:
        inp = row.get("inputs") or {}
        s_int = 0
        for v in support_vars:
            bit = inp.get(var_to_net[v])
            if bit not in (0, 1):
                return (
                    False,
                    f"输入位非 0/1: {v}={bit}",
                    {"enumerated_cases": enumerated, "compared_cases": 0, "dont_care_cases": len(set(dcs))},
                )
            s_int = (s_int << 1) | int(bit)
        row_by_int[s_int] = row.get("outputs") or {}

    one_set = set(ones)
    dc_set = set(dcs)
    compared = 0
    for s_int in range(enumerated):
        if s_int in dc_set:
            continue
        compared += 1
        exp_v = 1 if s_int in one_set else 0
        act_v = row_by_int.get(s_int, {}).get(out_net)
        if act_v != exp_v:
            return (
                False,
                f"输出 {out_net} 在状态 {s_int:0{len(support_vars)}b}({s_int}) 不等价：期望 {exp_v}，实际 {act_v}",
                {"enumerated_cases": enumerated, "compared_cases": compared, "dont_care_cases": len(dc_set)},
            )
    return (
        True,
        "ok",
        {"enumerated_cases": enumerated, "compared_cases": compared, "dont_care_cases": len(dc_set)},
    )


def _merge_reused_into_verify_graph(
    added_components: list[dict[str, Any]],
    added_net_nodes: dict[str, list[str]],
    reused_entries: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Include reused existing gates in the read-only verification graph so equivalence is proven end-to-end."""
    all_comps = copy.deepcopy(added_components)
    all_nets: dict[str, list[str]] = {k: list(v) for k, v in added_net_nodes.items()}
    seen_cids = {str(c.get("id") or "") for c in all_comps}
    for cid, entry in reused_entries.items():
        if cid in seen_cids:
            continue
        comp = entry.get("comp")
        if not isinstance(comp, dict):
            continue
        all_comps.append(copy.deepcopy(comp))
        seen_cids.add(cid)
        for pn, inm in (entry.get("in_map") or {}).items():
            lst = all_nets.setdefault(inm, [])
            nd = f"{cid}.{pn}"
            if nd not in lst:
                lst.append(nd)
        out_nm = str(entry.get("out_net") or "")
        out_pin = str(entry.get("out_pin") or "Y")
        if out_nm:
            lst = all_nets.setdefault(out_nm, [])
            nd = f"{cid}.{out_pin}"
            if nd not in lst:
                lst.append(nd)
    return all_comps, all_nets


def _try_map_outputs(
    base_alloc: _GateAllocator,
    var_to_net: dict[str, str],
    parsed_outputs: list[dict[str, Any]],
    order_indices: list[int],
    existing_logic_index: dict[str, Any],
) -> tuple[bool, _NetBuilder | None, list[str], str | None, list[str]]:
    """Run bounded greedy mapping over a given output order, returning (ok, builder, chosen_strats, failed_net, attempted_strats)."""
    cur_alloc = base_alloc.clone()
    cur_builder = _NetBuilder(cur_alloc, var_to_net, existing_logic_index=existing_logic_index)
    chosen_strats: list[str] = []
    attempted_all = ["inv_sop", "xor", "sop_nand"]

    for idx in order_indices:
        po = parsed_outputs[idx]
        best_step: tuple[tuple[int, int, int], _NetBuilder, str] | None = None
        for strat in attempted_all:
            trial_alloc = cur_alloc.clone()
            trial_builder = cur_builder.clone_with(trial_alloc)
            ok_step = _realize_single_output(
                trial_builder,
                po["support_vars"],
                po["ones"],
                po["dcs"],
                po["net"],
                strat,
            )
            if not ok_step:
                continue
            # Prefer fewer new packages, fewer added gates, more reused existing gates
            score = (
                trial_alloc.total_new_packages(),
                len(trial_alloc.added_components),
                -len(trial_builder.reused_entries),
            )
            if best_step is None or score < best_step[0]:
                best_step = (score, trial_builder, strat)
        if best_step is None:
            return False, None, chosen_strats, po["net"], attempted_all
        cur_builder = best_step[1]
        cur_alloc = cur_builder.alloc
        chosen_strats.append(f"{po['net']}:{best_step[2]}")

    return True, cur_builder, chosen_strats, None, attempted_all


def _detect_candidate_comb_feedback(
    candidate_netlist: dict[str, Any],
    in_nets: set[str],
    out_nets: set[str],
) -> tuple[bool, str]:
    """Check if any synthesized input net backward-depends combinatorially on any synthesized output net (P0-N02).

    Stops at sequential device boundaries (SEQ_CHIPS); traverses pure combinational devices & resistors.
    """
    if not in_nets or not out_nets:
        return False, ""
    comps_by_id: dict[str, dict[str, Any]] = {}
    chip_by_cid: dict[str, dict[str, Any]] = {}
    for c in (candidate_netlist.get("components") or []):
        if isinstance(c, dict) and c.get("id"):
            cid = str(c["id"])
            ch = chips_mod.get_chip(str(c.get("chip") or ""))
            if ch:
                comps_by_id[cid] = c
                chip_by_cid[cid] = ch

    net_drivers: dict[str, list[tuple[str, str]]] = {}
    comp_in_nets: dict[str, list[str]] = {cid: [] for cid in comps_by_id}
    res_other: dict[tuple[str, str], str] = {}
    res_pins: dict[str, dict[str, str]] = {}

    for net in (candidate_netlist.get("nets") or []):
        if not isinstance(net, dict) or not net.get("name"):
            continue
        nm = str(net["name"])
        for nd in (net.get("nodes") or []):
            s = str(nd).strip()
            if "." not in s:
                continue
            cid, pn = s.split(".", 1)
            comp = comps_by_id.get(cid)
            ch = chip_by_cid.get(cid)
            if not comp or not ch:
                continue
            cname = str(ch.get("name") or "")
            if cname == "RES":
                res_pins.setdefault(cid, {})[pn.upper()] = nm
                net_drivers.setdefault(nm, []).append((cid, pn.upper()))
                continue
            pi = chips_mod.resolve_pin(comp, pn)
            if not pi:
                continue
            pdir = str(pi.get("dir") or "")
            if pdir in ("out", "inout"):
                net_drivers.setdefault(nm, []).append((cid, str(pi["pin_name"])))
            if pdir in ("in", "inout"):
                comp_in_nets[cid].append(nm)

    for cid, pm in res_pins.items():
        if "A" in pm and "B" in pm:
            res_other[(cid, "A")] = pm["B"]
            res_other[(cid, "B")] = pm["A"]

    for start_in in sorted(in_nets):
        if start_in in ("VCC", "GND"):
            continue
        if start_in in out_nets:
            return True, f"输入网络 '{start_in}' 与综合输出网络直接重合，构成组合反馈环"
        visited: set[str] = {start_in}
        q: list[str] = [start_in]
        while q:
            cur = q.pop()
            for cid, pn in net_drivers.get(cur, ()):
                ch = chip_by_cid.get(cid)
                if not ch:
                    continue
                cname = str(ch.get("name") or "")
                if cname in sim_mod.SEQ_CHIPS:
                    continue
                if cname == "RES":
                    onet = res_other.get((cid, pn))
                    if onet and onet not in ("VCC", "GND"):
                        if onet in out_nets:
                            return True, f"输入网络 '{start_in}' 经电阻 {cid} 反向依赖综合输出 '{onet}'，形成组合反馈环"
                        if onet not in visited:
                            visited.add(onet)
                            q.append(onet)
                    continue
                for inm in comp_in_nets.get(cid, ()):
                    if not inm or inm in ("VCC", "GND"):
                        continue
                    if inm in out_nets:
                        return True, f"输入网络 '{start_in}' 经组合器件 {cid} 反向依赖综合输出 '{inm}'，形成组合反馈环（非纯组合函数）"
                    if inm not in visited:
                        visited.add(inm)
                        q.append(inm)
    return False, ""


def verify_candidate_netlist_outputs(
    candidate_netlist: dict[str, Any],
    verify_spec: dict[str, Any],
) -> tuple[bool, str, str, list[dict[str, Any]]]:
    """Verify every synthesized output directly on the FINAL candidate netlist (after remove/add/connect/move_pins).

    Checks:
      1. P0-N01: Every input pin anchor in `input_pin_bindings` still resolves to the EXACT same net in `candidate_netlist`.
      2. P0-N02: No input net combinatorially depends backward on any synthesized output net (rejects newly formed feedback loops).
      3. Exhaustive 2^k simulation of every synthesized output cone directly on `candidate_netlist`.
    Returns (ok, error_code, message, per_output_stats).
    """
    if not isinstance(candidate_netlist, dict) or not isinstance(verify_spec, dict):
        return False, "CANDIDATE_VERIFY_FAILED", "候选网表验证参数无效", []
    var_to_net = dict(verify_spec.get("var_to_net") or {})
    input_pin_bindings = dict(verify_spec.get("input_pin_bindings") or {})
    out_specs = verify_spec.get("outputs") or []
    cand_comps = list(candidate_netlist.get("components") or [])
    cand_comps_by_id = {str(c.get("id") or ""): c for c in cand_comps if isinstance(c, dict) and c.get("id")}
    cand_net_nodes: dict[str, list[str]] = {}
    cand_pin_to_nets: dict[str, set[str]] = {}
    for net in (candidate_netlist.get("nets") or []):
        if isinstance(net, dict) and net.get("name"):
            nm = str(net["name"])
            nodes = [str(x).strip() for x in (net.get("nodes") or []) if str(x).strip()]
            cand_net_nodes[nm] = nodes
            for nd in nodes:
                if "." in nd:
                    cid, pn = nd.split(".", 1)
                    comp = cand_comps_by_id.get(cid)
                    pi = chips_mod.resolve_pin(comp, pn) if comp else None
                    canon = f"{cid}.{pi['pin_name']}" if pi else nd
                    cand_pin_to_nets.setdefault(canon.upper(), set()).add(nm)

    # P0-N01: Re-resolve every input pin anchor on the final candidate netlist!
    for var_nm, canon_pin in input_pin_bindings.items():
        exp_net = var_to_net.get(var_nm)
        actual_nets = cand_pin_to_nets.get(canon_pin.upper(), set())
        if not exp_net or actual_nets != {exp_net}:
            return (
                False,
                "INPUT_ANCHOR_REWIRED",
                (
                    f"输入锚点 '{var_nm}' ({canon_pin}) 在最终候选网表中的绑定已改变："
                    f"综合基于网络 '{exp_net}'，但改线后实际连接为 {sorted(actual_nets) or '未连接'}。"
                    "禁止在同一次综合中既以该引脚作输入锚点又移动其连线！"
                ),
                [],
            )

    # P0-N02: Reject any newly formed combinational feedback loop from synthesized outputs back to input nets!
    out_net_set = {str(po["net"]) for po in out_specs if po.get("net")}
    in_net_set = set(var_to_net.values())
    has_fb, fb_msg = _detect_candidate_comb_feedback(candidate_netlist, in_net_set, out_net_set)
    if has_fb:
        return (
            False,
            "SYNTH_COMBINATIONAL_FEEDBACK",
            f"组合综合形成了新的组合反馈环：{fb_msg}。纯组合综合禁止产生反馈锁存环，如需时序反馈请通过触发器/显式 patch_netlist 设计。",
            [],
        )

    per_out: list[dict[str, Any]] = []
    for po in out_specs:
        v_ok, v_msg, v_stats = _verify_single_output_cone(
            list(po["support_vars"]),
            var_to_net,
            cand_comps,
            cand_net_nodes,
            str(po["net"]),
            list(po["ones"]),
            list(po["dcs"]),
        )
        if not v_ok:
            return False, "CANDIDATE_VERIFY_FAILED", f"最终候选网表端到端验证失败（可能因复用门被改线或跨输出耦合导致逻辑变化）: {v_msg}", per_out
        per_out.append({
            "net": str(po["net"]),
            "support_vars": list(po["support_vars"]),
            **v_stats,
        })
    return True, "", "ok", per_out


def synthesize_combinational_block(
    current_draft: dict[str, Any] | None,
    *,
    outputs_spec: list[dict[str, Any]],
    input_map: dict[str, str],
    inventory_limits: dict[str, int | None],
    dont_cares_expr: str | None = None,
    reclaim_dead_gates: bool = False,
) -> dict[str, Any]:
    """Synthesize one or more combinational outputs onto available gate inventory and verify equivalence."""
    if type(reclaim_dead_gates) is not bool:
        return {"ok": False, "code": "INVALID_PARAM_TYPE", "error": f"reclaim_dead_gates 必须是布尔值，实际为 {reclaim_dead_gates!r}"}
    if not isinstance(outputs_spec, list) or not outputs_spec:
        return {"ok": False, "code": "INVALID_SPEC", "error": "outputs 必须是非空数组"}
    if len(outputs_spec) > MAX_SYNTH_OUTPUTS:
        return {"ok": False, "code": "INVALID_SPEC", "error": f"单次综合输出数不能超过 {MAX_SYNTH_OUTPUTS}"}
    if not isinstance(input_map, dict) or not input_map:
        return {"ok": False, "code": "INVALID_SPEC", "error": "input_map 必须是非空对象，例如 {'Q3':'U1.Q3', 'Q2':'U1.Q2'}"}
    if len(input_map) > MAX_INPUT_MAP_VARS:
        return {
            "ok": False,
            "code": "SUPPORT_LIMIT_EXCEEDED",
            "error": f"input_map 最多包含 {MAX_INPUT_MAP_VARS} 个输入信号（且单个输出最多依赖 {MAX_SYNTH_VARS} 个变量），实际 {len(input_map)}",
        }

    var_order = list(input_map.keys())
    try:
        lv._validate_var_list(var_order, max_vars=MAX_INPUT_MAP_VARS)
    except lv.ExprError as exc:
        return {"ok": False, "code": "INVALID_SPEC", "error": str(exc)}
    var_by_upper = {v.upper(): v for v in var_order}

    draft = current_draft if isinstance(current_draft, dict) else {"components": [], "inputs": [], "outputs": [], "nets": []}
    existing_comps = list(draft.get("components") or [])
    existing_nets_list = list(draft.get("nets") or [])
    existing_net_names = {str(n.get("name") or "") for n in existing_nets_list if isinstance(n, dict) and n.get("name")}
    existing_net_names_upper = {x.upper() for x in existing_net_names}
    existing_comps_by_id = {str(c.get("id") or ""): c for c in existing_comps if isinstance(c, dict) and c.get("id")}
    known_inputs = {
        str(i.get("name") or "").upper(): str(i.get("name") or "")
        for i in (draft.get("inputs") or [])
        if isinstance(i, dict) and i.get("name")
    }

    # Map each var in input_map to an existing net (if pin already owned) or a clean net name + pin anchor
    pin_to_net: dict[str, str] = {}
    for net in existing_nets_list:
        if not isinstance(net, dict):
            continue
        nm = str(net.get("name") or "").strip()
        for nd in (net.get("nodes") or []):
            s = str(nd).strip()
            if "." in s:
                cid, pn = s.split(".", 1)
                comp = existing_comps_by_id.get(cid)
                pi = chips_mod.resolve_pin(comp, pn) if comp else None
                canon = f"{cid}.{pi['pin_name']}" if pi else s
                pin_to_net.setdefault(canon, nm)

    var_to_net: dict[str, str] = {}
    seen_src_nets_upper: set[str] = set()
    input_pin_anchors: dict[str, str] = {}
    input_pin_bindings: dict[str, str] = {}
    input_source_cids: set[str] = set()
    for var_nm, raw_src in input_map.items():
        s = str(raw_src or "").strip()
        if not s:
            return {"ok": False, "code": "INVALID_SPEC", "error": f"input_map['{var_nm}'] 不能为空"}
        if s.upper() in ("VCC", "GND"):
            return {"ok": False, "code": "INVALID_SPEC", "error": f"input_map['{var_nm}'] 不应为常量电源 '{s}'，请直接在 expr 中写 1/0 或 VCC/GND"}
        if "." in s:
            cid, pn = s.split(".", 1)
            comp = existing_comps_by_id.get(cid)
            if comp is None:
                return {"ok": False, "code": "INVALID_PIN", "error": f"input_map['{var_nm}'] 引用了草稿中不存在的器件 '{cid}'"}
            pi = chips_mod.resolve_pin(comp, pn)
            if pi is None:
                return {"ok": False, "code": "INVALID_PIN", "error": f"input_map['{var_nm}'] 引脚无效: '{s}'"}
            input_source_cids.add(cid)
            canon = f"{cid}.{pi['pin_name']}"
            input_pin_bindings[var_nm] = canon
            if canon in pin_to_net:
                resolved_net = pin_to_net[canon]
            else:
                base_nm = canon.replace(".", "_")
                cand_nm = base_nm
                seq_i = 1
                while cand_nm.upper() in existing_net_names_upper:
                    cand_nm = f"SIG_{base_nm}_{seq_i}"
                    seq_i += 1
                resolved_net = cand_nm
                input_pin_anchors[resolved_net] = canon
                existing_net_names.add(resolved_net)
                existing_net_names_upper.add(resolved_net.upper())
        else:
            if s in existing_net_names:
                resolved_net = s
            elif s.upper() in known_inputs:
                resolved_net = known_inputs[s.upper()]
                input_pin_anchors[resolved_net] = resolved_net
            else:
                return {
                    "ok": False,
                    "code": "INVALID_SPEC",
                    "error": f"input_map['{var_nm}']='{s}' 既不是草稿中的网络/外部输入端口，也不是 '器件.引脚' 格式",
                }
        if resolved_net.upper() in seen_src_nets_upper:
            return {
                "ok": False,
                "code": "INVALID_SPEC",
                "error": f"input_map 中多个变量映射到同一条网络 '{resolved_net}'，请合并为单个变量名",
            }
        seen_src_nets_upper.add(resolved_net.upper())
        var_to_net[var_nm] = resolved_net

    # Parse global don't-care AST (evaluated per-output on that output's support set)
    dc_ast = None
    dc_vars_canon: list[str] = []
    if dont_cares_expr and str(dont_cares_expr).strip():
        try:
            dc_ast, dc_vs = lv.parse_bool_expr(str(dont_cares_expr))
            extra_dc = [v for v in dc_vs if v.upper() not in var_by_upper]
            if extra_dc:
                return {"ok": False, "code": "INVALID_SPEC", "error": f"dont_cares_expr 包含未在 input_map 中声明的变量: {extra_dc}"}
            dc_vars_canon = [var_by_upper[v.upper()] for v in dc_vs]
        except lv.ExprError as exc:
            return {"ok": False, "code": "INVALID_SPEC", "error": f"dont_cares_expr 解析失败: {exc}"}

    # Parse every output spec with STRICT, UNAMBIGUOUS contracts (P0-01)
    parsed_outputs: list[dict[str, Any]] = []
    seen_out_nets: set[str] = set()
    replaced_comp_ids: list[str] = []
    replaced_drivers_info: list[dict[str, Any]] = []
    _REPLACEABLE_GATE_CHIPS = frozenset({"74HC00", "74HC01", "74HC03", "74HC04", "74HC08", "74HC10", "74HC12", "74HC20", "74HC32", "74HC86"})

    for out_idx, item in enumerate(outputs_spec):
        if not isinstance(item, dict):
            return {"ok": False, "code": "INVALID_SPEC", "error": f"outputs[{out_idx}] 必须是对象: {item}"}
        out_net = str(item.get("net") or "").strip()
        if not out_net or out_net.upper() in ("VCC", "GND"):
            return {"ok": False, "code": "INVALID_SPEC", "error": f"outputs[{out_idx}] 输出网络名无效: {out_net!r}"}
        if out_net.upper() in seen_out_nets:
            return {"ok": False, "code": "INVALID_SPEC", "error": f"输出网络名重复: {out_net!r}"}

        has_expr = bool(item.get("expr") is not None and str(item.get("expr")).strip())
        has_pred = item.get("predicate") is not None
        if has_expr and has_pred:
            return {
                "ok": False,
                "code": "INVALID_SPEC",
                "field": f"outputs[{out_idx}]",
                "error": f"输出 '{out_net}' 不能同时指定 expr 与 predicate，请二选一（物理电平表达式用 expr；逻辑谓词+有效电平用 predicate + active_level）。",
            }
        if not has_expr and not has_pred:
            return {
                "ok": False,
                "code": "INVALID_SPEC",
                "field": f"outputs[{out_idx}]",
                "error": f"输出 '{out_net}' 必须提供 expr 或 predicate 之一。",
            }

        # P0-01: Reject ambiguous polarity / ignored predicate-only fields when using physical `expr`!
        if has_expr:
            if "active_level" in item and item.get("active_level") is not None:
                return {
                    "ok": False,
                    "code": "AMBIGUOUS_OUTPUT_POLARITY",
                    "field": f"outputs[{out_idx}]",
                    "error": (
                        f"输出 '{out_net}' 同时传入了 expr 与 active_level={item.get('active_level')!r}："
                        "expr 已直接表示物理输出电平（不会被 active_level 自动取反）！"
                        "若需低有效输出，请直接把取反写进 expr（如 '~(...)'）并删除 active_level，或改用 predicate + active_level。"
                    ),
                    "allowed_forms": ["physical_expression (expr only)", "logical_predicate (predicate + active_level)"],
                }
            bad_extra = [k for k in _EXPR_FORBIDDEN_FIELDS if k != "active_level" and k in item and item.get(k) is not None]
            if bad_extra:
                return {
                    "ok": False,
                    "code": "INVALID_SPEC",
                    "field": f"outputs[{out_idx}]",
                    "error": (
                        f"输出 '{out_net}' 使用 expr 模式时不支持 predicate 专属参数 {bad_extra}（绝不静默忽略）。"
                        "如需域约束或无关项请改用 predicate 模式或顶层 dont_cares_expr。"
                    ),
                }

        rep_spec = item.get("replace_driver")
        exp_drv = ""
        exp_consumers: list[str] | None = None
        allow_shared_net_replace = False
        if isinstance(rep_spec, dict):
            exp_drv = str(rep_spec.get("expected_driver") or "").strip()
            if isinstance(rep_spec.get("expected_consumers"), list):
                exp_consumers = [str(x).strip() for x in rep_spec["expected_consumers"] if str(x).strip()]
            raw_asnr = rep_spec.get("allow_shared_net_replace", False)
            if type(raw_asnr) is not bool:
                return {"ok": False, "code": "INVALID_PARAM_TYPE", "error": f"outputs[{out_idx}].replace_driver.allow_shared_net_replace 必须是布尔值，实际为 {raw_asnr!r}"}
            allow_shared_net_replace = raw_asnr
        elif isinstance(rep_spec, str):
            exp_drv = rep_spec.strip()
        elif isinstance(item.get("expected_driver"), str):
            exp_drv = str(item.get("expected_driver") or "").strip()

        existing_drivers: list[tuple[str, str, str]] = []
        same_net_consumers: list[str] = []
        if out_net in existing_net_names:
            for en in existing_nets_list:
                if str(en.get("name") or "") == out_net:
                    for nd in (en.get("nodes") or []):
                        if "." in str(nd):
                            ec, ep = str(nd).split(".", 1)
                            ecomp = existing_comps_by_id.get(ec)
                            ech = chips_mod.get_chip(str(ecomp.get("chip") or "")) if ecomp else None
                            epi = chips_mod.resolve_pin(ecomp, ep) if ecomp else None
                            if ech and epi and epi.get("dir") == "out" and ech.get("output_type") == "totem":
                                existing_drivers.append((f"{ec}.{epi['pin_name']}", ec, str(ech.get("name") or "")))
                            elif ech and epi and epi.get("dir") in ("in", "inout", "passive"):
                                same_net_consumers.append(f"{ec}.{epi['pin_name']}")
        if exp_drv and not existing_drivers:
            return {
                "ok": False,
                "code": "DRIVER_MISMATCH",
                "actual_driver": None,
                "error": f"replace_driver 校验失败：网络 '{out_net}' 当前不存在推挽驱动源，与 expected_driver='{exp_drv}' 不一致。",
            }
        if existing_drivers:
            if not exp_drv:
                nd0 = existing_drivers[0][0]
                return {
                    "ok": False,
                    "code": "OUTPUT_NET_ALREADY_DRIVEN",
                    "existing_driver": nd0,
                    "consumers": same_net_consumers,
                    "error": (
                        f"目标输出网络 '{out_net}' 已有推挽驱动源 '{nd0}'，请更换输出网络名、"
                        f"或传入 replace_driver={{'expected_driver': '{nd0}'}} 进行安全原子替换。"
                    ),
                }
            if len(existing_drivers) != 1:
                return {
                    "ok": False,
                    "code": "UNSAFE_DRIVER_REPLACE",
                    "error": f"目标输出网络 '{out_net}' 存在多个驱动源 {[d[0] for d in existing_drivers]}，拒绝自动替换，请先用 patch_netlist 清理冲突。",
                }
            drv_pin, drv_cid, drv_chip = existing_drivers[0]
            if drv_pin.upper() != exp_drv.upper():
                return {
                    "ok": False,
                    "code": "DRIVER_MISMATCH",
                    "actual_driver": drv_pin,
                    "error": f"replace_driver 校验失败：网络 '{out_net}' 的实际驱动源为 '{drv_pin}'，与 expected_driver='{exp_drv}' 不一致，已拒绝替换。",
                }
            if drv_chip not in _REPLACEABLE_GATE_CHIPS:
                return {
                    "ok": False,
                    "code": "UNSAFE_DRIVER_REPLACE",
                    "error": f"旧驱动源 '{drv_pin}' 属于非纯门器件 '{drv_chip}'，不允许自动移除，请先通过 patch_netlist 明确改线。",
                }
            if exp_consumers is not None:
                if {c.upper() for c in same_net_consumers} != {c.upper() for c in exp_consumers}:
                    return {
                        "ok": False,
                        "code": "UNSAFE_DRIVER_REPLACE",
                        "actual_consumers": same_net_consumers,
                        "error": f"网络 '{out_net}' 的实际负载 {same_net_consumers} 与 expected_consumers={exp_consumers} 不一致，拒绝替换。",
                    }
            elif len(same_net_consumers) > 1 and not allow_shared_net_replace:
                return {
                    "ok": False,
                    "code": "UNSAFE_DRIVER_REPLACE",
                    "actual_consumers": same_net_consumers,
                    "error": (
                        f"目标输出网络 '{out_net}' 存在多个共享扇出负载 {same_net_consumers}，"
                        "为防意外影响共享支路已拒绝替换；如确认替换整网请传 expected_consumers 或 allow_shared_net_replace=true。"
                    ),
                }
            if any(str(v).strip().upper().startswith(f"{drv_cid.upper()}.") for v in input_map.values()):
                return {
                    "ok": False,
                    "code": "UNSAFE_DRIVER_REPLACE",
                    "error": f"旧驱动门 '{drv_cid}' 同时被当前 input_map 引用，不能在替换时删除。",
                }
            other_out_nets = [
                str(en.get("name") or "")
                for en in existing_nets_list
                if str(en.get("name") or "") != out_net
                and any(str(nd).split(".", 1)[0] == drv_cid and str(nd).upper() == drv_pin.upper() for nd in (en.get("nodes") or []))
            ]
            if other_out_nets:
                return {
                    "ok": False,
                    "code": "UNSAFE_DRIVER_REPLACE",
                    "error": f"旧驱动门 '{drv_pin}' 仍驱动其他网络 {other_out_nets}，存在共享扇出，拒绝自动删除。",
                }
            if drv_cid not in replaced_comp_ids:
                replaced_comp_ids.append(drv_cid)
                replaced_drivers_info.append({
                    "net": out_net,
                    "replaced_driver": drv_pin,
                    "removed_component": drv_cid,
                    "preserved_consumers": same_net_consumers,
                })
        seen_out_nets.add(out_net.upper())

        # Compute per-output support variables (P1-03: enforce <= MAX_SYNTH_VARS per output!)
        ones_list: list[int] = []
        dcs_set: set[int] = set()
        support_vars: list[str] = []

        if has_expr:
            try:
                ast_o, vs_o = lv.parse_bool_expr(str(item["expr"]))
                extra = [v for v in vs_o if v.upper() not in var_by_upper]
                if extra:
                    return {
                        "ok": False,
                        "code": "INVALID_SPEC",
                        "field": f"outputs[{out_idx}].expr",
                        "error": f"输出 '{out_net}' 的 expr 引用了未声明变量: {extra}（请使用 input_map 中的变量名，而非直接写物理引脚）",
                    }
                used_set = {var_by_upper[v.upper()] for v in vs_o}
                if dc_ast is not None:
                    used_set.update(dc_vars_canon)
                support_vars = [v for v in var_order if v in used_set]
                if not support_vars:
                    # Constant expression like "1" or "0"
                    const_val = lv.eval_bool_ast(ast_o, {})
                    return {
                        "ok": False,
                        "code": "TRIVIAL_CONSTANT_OUTPUT",
                        "error": f"输出 '{out_net}' 恒为常量 {'VCC(1)' if const_val else 'GND(0)'}，无需逻辑门综合，请直接用 tie_pins。",
                    }
                if len(support_vars) > MAX_SYNTH_VARS:
                    return {
                        "ok": False,
                        "code": "SUPPORT_LIMIT_EXCEEDED",
                        "field": f"outputs[{out_idx}]",
                        "max_support": MAX_SYNTH_VARS,
                        "actual_support": len(support_vars),
                        "support_vars": support_vars,
                        "error": (
                            f"输出 '{out_net}' 依赖 {len(support_vars)} 个变量 ({support_vars})，超过单输出上限 {MAX_SYNTH_VARS}。"
                            "请将其拆分为 2 个 ≤6 变量的中间输出（如分别综合前后两级条件），再用 1 个门合并。"
                        ),
                    }
                for s_int, bits in enumerate(itertools.product((0, 1), repeat=len(support_vars))):
                    env = dict(zip(support_vars, bits))
                    if dc_ast is not None and lv.eval_bool_ast(dc_ast, env) == 1:
                        dcs_set.add(s_int)
                        continue
                    if lv.eval_bool_ast(ast_o, env) == 1:
                        ones_list.append(s_int)
            except lv.ExprError as exc:
                return {"ok": False, "code": "INVALID_SPEC", "field": f"outputs[{out_idx}].expr", "error": f"输出 '{out_net}' 表达式错误: {exc}"}
        else:
            if not isinstance(item.get("predicate"), dict):
                return {"ok": False, "code": "INVALID_SPEC", "field": f"outputs[{out_idx}].predicate", "error": f"输出 '{out_net}' 的 predicate 必须是对象"}
            bus_raw = item.get("bus") or var_order
            if not isinstance(bus_raw, list) or not bus_raw:
                return {"ok": False, "code": "INVALID_SPEC", "field": f"outputs[{out_idx}].bus", "error": f"输出 '{out_net}' 的 bus 必须是非空变量名列表"}
            bus_arg: list[str] = []
            for bx in bus_raw:
                bx_u = str(bx).strip().upper()
                if bx_u not in var_by_upper:
                    return {"ok": False, "code": "INVALID_SPEC", "field": f"outputs[{out_idx}].bus", "error": f"输出 '{out_net}' 的 bus 包含不在 input_map 中的变量 '{bx}'"}
                bus_arg.append(var_by_upper[bx_u])
            act_lvl = item.get("active_level", 1)
            if isinstance(act_lvl, bool) or not isinstance(act_lvl, int) or act_lvl not in (0, 1):
                return {"ok": False, "code": "INVALID_SPEC", "field": f"outputs[{out_idx}].active_level", "error": f"输出 '{out_net}' 的 active_level 必须是 0 或 1"}
            bo = str(item.get("bit_order") or "msb_first").strip().lower()
            dom = item.get("domain")
            raw_udc = item.get("use_outside_domain_as_dont_care", False)
            if type(raw_udc) is not bool:
                return {"ok": False, "code": "INVALID_PARAM_TYPE", "error": f"outputs[{out_idx}].use_outside_domain_as_dont_care 必须是布尔值，实际为 {raw_udc!r}"}
            use_dc = raw_udc
            pred = item["predicate"]
            op_p = str(pred.get("op") or "").lower()
            p_ast = None
            p_extra_vars: set[str] = set()
            if op_p == "expr":
                try:
                    p_ast, p_vs = lv.parse_bool_expr(str(pred.get("expr") or ""))
                    bad_pv = [v for v in p_vs if v.upper() not in var_by_upper]
                    if bad_pv:
                        return {"ok": False, "code": "INVALID_SPEC", "error": f"输出 '{out_net}' predicate.expr 引用了未声明变量: {bad_pv}"}
                    p_extra_vars = {var_by_upper[v.upper()] for v in p_vs}
                except lv.ExprError as exc:
                    return {"ok": False, "code": "INVALID_SPEC", "error": f"输出 '{out_net}' predicate.expr 错误: {exc}"}

            used_set = set(bus_arg) | p_extra_vars
            if dc_ast is not None:
                used_set.update(dc_vars_canon)
            support_vars = [v for v in var_order if v in used_set]
            if len(support_vars) > MAX_SYNTH_VARS:
                return {
                    "ok": False,
                    "code": "SUPPORT_LIMIT_EXCEEDED",
                    "field": f"outputs[{out_idx}]",
                    "max_support": MAX_SYNTH_VARS,
                    "actual_support": len(support_vars),
                    "support_vars": support_vars,
                    "error": f"输出 '{out_net}' 依赖 {len(support_vars)} 个变量 ({support_vars})，超过单输出上限 {MAX_SYNTH_VARS}。",
                }

            # Validate predicate structure via logic_verifier
            try:
                chk = lv.check_predicate(
                    list(bus_arg),
                    pred,
                    "0",
                    bit_order=bo,
                    active_level=act_lvl,
                    domain=dom,
                )
            except lv.ExprError as exc:
                return {"ok": False, "code": "INVALID_SPEC", "error": f"输出 '{out_net}' 谓词错误: {exc}"}

            exp_asserted_ints = {
                int(tok.split("(")[1].rstrip(")"))
                for tok in (chk.get("expected_asserted_states") or [])
            }
            full_max = (1 << len(bus_arg)) - 1
            if dom is None:
                dom_set_b = set(range(1 << len(bus_arg)))
            elif isinstance(dom, dict):
                dom_set_b = set(range(int(dom.get("min", 0)), int(dom.get("max", full_max)) + 1))
            else:
                dom_set_b = {int(x) for x in dom}

            bus_upper_list = [x.upper() for x in bus_arg]
            sup_upper_idx = {v.upper(): i for i, v in enumerate(support_vars)}
            for s_int, bits in enumerate(itertools.product((0, 1), repeat=len(support_vars))):
                env = dict(zip(support_vars, bits))
                if dc_ast is not None and lv.eval_bool_ast(dc_ast, env) == 1:
                    dcs_set.add(s_int)
                    continue
                b_val = 0
                for b_i, bu in enumerate(bus_upper_list):
                    bit_v = bits[sup_upper_idx[bu]]
                    if bo == "msb_first":
                        b_val = (b_val << 1) | bit_v
                    else:
                        b_val |= (bit_v << b_i)
                if b_val not in dom_set_b:
                    if use_dc:
                        dcs_set.add(s_int)
                        continue
                    holds = False
                else:
                    if op_p == "expr":
                        holds = bool(lv.eval_bool_ast(p_ast, env))
                    elif op_p == "eq":
                        holds = b_val == pred["value"]
                    elif op_p == "ne":
                        holds = b_val != pred["value"]
                    elif op_p == "ge":
                        holds = b_val >= pred["value"]
                    elif op_p == "gt":
                        holds = b_val > pred["value"]
                    elif op_p == "le":
                        holds = b_val <= pred["value"]
                    elif op_p == "lt":
                        holds = b_val < pred["value"]
                    elif op_p == "in":
                        holds = b_val in set(pred["values"])
                    elif op_p == "range":
                        holds = pred["min"] <= b_val <= pred["max"]
                    else:
                        holds = b_val in exp_asserted_ints
                out_v = act_lvl if holds else (1 - act_lvl)
                if out_v == 1:
                    ones_list.append(s_int)

        n_sup = len(support_vars)
        care = [s for s in range(1 << n_sup) if s not in dcs_set]
        if not care:
            return {
                "ok": False,
                "code": "ALL_DONT_CARE_OUTPUT",
                "error": f"输出 '{out_net}' 在所有 {1 << n_sup} 种输入组合下均为无关项 (don't-care)，缺乏有效逻辑约束，已拒绝综合。",
            }
        if all(s in set(ones_list) for s in care) or all(s not in set(ones_list) for s in care):
            const_v = "VCC(1)" if care[0] in set(ones_list) else "GND(0)"
            return {
                "ok": False,
                "code": "TRIVIAL_CONSTANT_OUTPUT",
                "error": f"输出 '{out_net}' 在有效域内恒为常量 {const_v}，无需逻辑门综合，请直接用 tie_pins 接 {const_v}。",
            }

        raw_mt = item.get("move_targets", False)
        if type(raw_mt) is not bool:
            return {"ok": False, "code": "INVALID_PARAM_TYPE", "error": f"outputs[{out_idx}].move_targets 必须是布尔值，实际为 {raw_mt!r}"}
        targets = [str(t).strip() for t in (item.get("targets") or []) if str(t).strip()]
        parsed_outputs.append({
            "net": out_net,
            "support_vars": support_vars,
            "ones": ones_list,
            "dcs": sorted(dcs_set),
            "targets": targets,
            "move_targets": raw_mt,
        })

    # Reject duplicate canonical target pins across outputs & collect target component IDs
    # P0-N01: Also reject rewiring (move_targets=True) any pin currently used as an input_map anchor!
    input_anchor_pins_upper = {cp.upper(): vnm for vnm, cp in input_pin_bindings.items()}
    seen_targets: dict[str, str] = {}
    all_pending_targets: list[str] = []
    target_comp_ids: set[str] = set()
    for po in parsed_outputs:
        for raw_t in po["targets"]:
            all_pending_targets.append(raw_t)
            if "." in raw_t:
                tcid, tpin = raw_t.split(".", 1)
                target_comp_ids.add(tcid)
                tcomp = existing_comps_by_id.get(tcid)
                tpi = chips_mod.resolve_pin(tcomp, tpin) if tcomp else None
                canon_t = f"{tcid}.{tpi['pin_name']}" if tpi else raw_t
            else:
                canon_t = raw_t
            key_t = canon_t.upper()
            if po.get("move_targets") and key_t in input_anchor_pins_upper:
                vnm_conflict = input_anchor_pins_upper[key_t]
                return {
                    "ok": False,
                    "code": "INPUT_ANCHOR_REWIRED",
                    "error": (
                        f"引脚 '{canon_t}' 同时被 input_map['{vnm_conflict}'] 用作输入锚点，"
                        f"又被输出 '{po['net']}' 以 move_targets=true 改线，会导致物理绑定与证明对象错位；请拆分为两步或直接用网络名作输入。"
                    ),
                }
            if key_t in seen_targets:
                return {
                    "ok": False,
                    "code": "DUPLICATE_SYNTH_TARGET",
                    "error": f"多个输出同时指定了相同目标引脚 '{canon_t}'（{seen_targets[key_t]} 与 {po['net']}），禁止重复驱动同一目标脚。",
                }
            seen_targets[key_t] = po["net"]

    # P0-03 + P1-01: Conservative recursive liveness analysis protecting input_source_cids (even if currently unwired!)
    pending_in_nets = set(var_to_net.values())
    liveness_before = na_mod.analyze_liveness(
        draft,
        protected_nets=seen_out_nets,
        protected_components=input_source_cids,
        pending_targets=all_pending_targets,
        pending_inputs=pending_in_nets,
    )
    dead_before_set = set(liveness_before["dead_components"])

    # 1) Recursive upstream orphans caused EXCLUSIVELY by replacing old drivers (always safe to reclaim atomically!)
    newly_orphaned_by_replace: list[str] = []
    if replaced_comp_ids:
        liveness_after_rep = na_mod.analyze_liveness(
            draft,
            protected_nets=seen_out_nets,
            protected_components=input_source_cids,
            pending_targets=all_pending_targets,
            pending_inputs=pending_in_nets,
            exclude_components=replaced_comp_ids,
        )
        newly_orphaned_by_replace = sorted(set(liveness_after_rep["dead_components"]) - dead_before_set)

    # 2) Optional explicit reclamation of pre-existing dead gates in draft (`reclaim_dead_gates=True`)
    reclaimed_preexisting_dead: list[str] = []
    if reclaim_dead_gates and dead_before_set:
        reclaimed_preexisting_dead = sorted(dead_before_set - set(replaced_comp_ids) - input_source_cids)

    reclaimed_dead_gates = sorted(set(newly_orphaned_by_replace) | set(reclaimed_preexisting_dead))
    total_removed_ids = list(dict.fromkeys([*replaced_comp_ids, *reclaimed_dead_gates]))
    removed_set = set(total_removed_ids)

    # P0-01: Exclude BOTH removed gates AND any pure gates whose inputs are being rewired (targets) + their forward cone!
    rewired_cone_cids = na_mod.collect_forward_pure_gates(draft, target_comp_ids)
    logic_index = na_mod.build_logic_index(
        draft,
        excluded_components=removed_set | rewired_cone_cids,
        protected_output_nets=seen_out_nets,
    )

    alloc_existing_comps = [c for c in existing_comps if str(c.get("id") or "") not in removed_set] if removed_set else existing_comps
    base_alloc = _GateAllocator(alloc_existing_comps, inventory_limits, existing_net_names | seen_out_nets)

    # P1-02: Bounded multi-order mapping (default order + complexity-descending + reversed when 2..4 outputs)
    n_out = len(parsed_outputs)
    orderings: list[list[int]] = [list(range(n_out))]
    if 2 <= n_out <= 4:
        by_complexity = sorted(
            range(n_out),
            key=lambda i: (-len(parsed_outputs[i]["support_vars"]), -min(len(parsed_outputs[i]["ones"]), (1 << len(parsed_outputs[i]["support_vars"])) - len(parsed_outputs[i]["ones"]) - len(parsed_outputs[i]["dcs"]))),
        )
        if by_complexity not in orderings:
            orderings.append(by_complexity)
        rev_ord = list(reversed(range(n_out)))
        if rev_ord not in orderings:
            orderings.append(rev_ord)

    best_overall: tuple[tuple[int, int, int], _NetBuilder, list[str]] | None = None
    last_failed_net = parsed_outputs[0]["net"]
    attempted_strats: list[str] = ["inv_sop", "xor", "sop_nand"]

    for ord_idx in orderings:
        ok_m, bld, strats, failed_net, att = _try_map_outputs(
            base_alloc, var_to_net, parsed_outputs, ord_idx, logic_index
        )
        attempted_strats = att
        if ok_m and bld is not None:
            sc = (bld.alloc.total_new_packages(), len(bld.alloc.added_components), -len(bld.reused_entries))
            if best_overall is None or sc < best_overall[0]:
                best_overall = (sc, bld, strats)
        elif failed_net:
            last_failed_net = failed_net

    if best_overall is None:
        # P0-02 + P0-03: Never claim proven UNSAT on heuristic failure; surface reclaimable dead gates & alt devices!
        rem_dead_in_draft = sorted(dead_before_set - removed_set)
        alt_devices = na_mod.find_unused_alt_comb_devices(draft, inventory_limits)
        cur_resources = base_alloc.resource_snapshot()
        recovery_actions: list[str] = []
        if rem_dead_in_draft:
            recovery_actions.append(
                f"当前草稿存在 {len(rem_dead_in_draft)} 个无消费者的孤立死门 {rem_dead_in_draft}（可回收单元: {liveness_before['reclaimable_units']}，"
                f"可释放整片封装: {liveness_before['reclaimable_packages']}）。请重新调用 synthesize_comb(..., reclaim_dead_gates=true) 自动回收并重综合，或用 patch_netlist(remove_components=...) 清理！"
            )
        if logic_index.get("reusable_signals"):
            recovery_actions.append("草稿中已有可复用的反相/中间门信号（见 reusable_signals），可改写表达式复用已有网络。")
        if alt_devices:
            alt_names = ", ".join(f"{d['chip']}(剩{d['remaining_packages']}片)" for d in alt_devices[:6])
            recovery_actions.append(
                f"当前库存中尚有未纳入标准推挽门综合池的组合器件可用：{alt_names}（如 74HC138/74HC151/74HC153 或开漏门+上拉），"
                "可用 patch_netlist 手工搭建，切勿直接断言硬件库存无解！"
            )
        recovery_actions.append("若属有效域内译码，核实上游电路已独立保证可达域后再化简，或拆分公共子表达式减少门数。")

        if rem_dead_in_draft:
            return {
                "ok": False,
                "code": "RECLAIMABLE_CAPACITY_AVAILABLE",
                "proof_status": "NOT_PROVEN",
                "search_complete": False,
                "error": (
                    f"按当前占用未能映射输出 '{last_failed_net}'，但草稿中存在 {len(rem_dead_in_draft)} 个可安全回收的孤立死门 "
                    f"({liveness_before['reclaimable_units']})！并非硬件库存不足。"
                ),
                "attempted_strategies": attempted_strats,
                "current_resources": cur_resources,
                "remaining_gate_resources": cur_resources,
                "reclaimable_dead_gates": rem_dead_in_draft,
                "reclaimable_resources": {
                    "units": liveness_before["reclaimable_units"],
                    "packages": liveness_before["reclaimable_packages"],
                    "dead_cones": liveness_before["dead_cones"],
                },
                "reusable_signals": logic_index.get("reusable_signals") or [],
                "unsupported_available_devices": alt_devices,
                "recovery_actions": recovery_actions,
                "hint": recovery_actions[0],
            }

        return {
            "ok": False,
            "code": "MAPPING_NOT_FOUND",
            "proof_status": "NOT_PROVEN",
            "search_complete": False,
            "error": (
                f"在当前推挽标准门池 ({', '.join(_GATE_SPECS.keys())}) 与有限启发式策略下未能映射输出 '{last_failed_net}'（尚未证明所有物理实现不可行）。"
            ),
            "attempted_strategies": attempted_strats,
            "current_resources": cur_resources,
            "remaining_gate_resources": cur_resources,
            "reclaimable_dead_gates": [],
            "reusable_signals": logic_index.get("reusable_signals") or [],
            "unsupported_available_devices": alt_devices,
            "recovery_actions": recovery_actions,
            "hint": " ".join(recovery_actions[:2]),
        }

    final_builder = best_overall[1]
    final_alloc = final_builder.alloc
    chosen_strats = best_overall[2]

    # Formal end-to-end exhaustive verification per output over its support_vars (INCLUDING any reused existing gates!)
    verify_comps, verify_nets = _merge_reused_into_verify_graph(
        final_alloc.added_components,
        final_builder.net_nodes,
        final_builder.reused_entries,
    )
    per_output_verification: list[dict[str, Any]] = []
    total_enumerated = 0
    total_compared = 0
    total_dcs = 0
    for po in parsed_outputs:
        v_ok, v_msg, v_stats = _verify_single_output_cone(
            po["support_vars"],
            var_to_net,
            verify_comps,
            verify_nets,
            po["net"],
            po["ones"],
            po["dcs"],
        )
        if not v_ok:
            return {
                "ok": False,
                "code": "SYNTHESIS_VERIFY_FAILED",
                "error": v_msg,
            }
        per_output_verification.append({
            "net": po["net"],
            "support_vars": po["support_vars"],
            **v_stats,
        })
        total_enumerated += v_stats["enumerated_cases"]
        total_compared += v_stats["compared_cases"]
        total_dcs += v_stats["dont_care_cases"]

    # Build clean connect_nets (including any brand-new input pin anchors) + drive_targets
    connect_nets: list[dict[str, Any]] = []
    for nm, nodes in final_builder.net_nodes.items():
        merged = list(nodes)
        if nm in input_pin_anchors and input_pin_anchors[nm] not in merged:
            merged.insert(0, input_pin_anchors[nm])
        connect_nets.append({"net": nm, "nodes": merged})

    drive_targets = [
        {"net": po["net"], "targets": po["targets"], "move_targets": po["move_targets"]}
        for po in parsed_outputs
        if po["targets"]
    ]

    reused_summary = [
        {"comp_id": cid, "chip": ent["chip"], "net": ent["out_net"]}
        for cid, ent in sorted(final_builder.reused_entries.items())
    ]

    # Single-output backward-compatible verified_cases uses exact compared_cases; multi-output uses sum of compared_cases
    # (when all outputs share identical support & no DCs, single-output compared_cases == 1 << n).
    verified_cases_val = per_output_verification[0]["compared_cases"] if len(per_output_verification) == 1 else total_compared

    return {
        "ok": True,
        "added_components": final_alloc.added_components,
        "remove_components": total_removed_ids,
        "replaced_drivers": replaced_drivers_info,
        "reclaimed_dead_gates": reclaimed_dead_gates,
        "orphan_candidates": newly_orphaned_by_replace,
        "reused_signals": reused_summary,
        "connect_nets": connect_nets,
        "drive_targets": drive_targets,
        "gate_count": len(final_alloc.added_components),
        "new_packages": dict(final_alloc.new_packages_opened),
        "strategies": chosen_strats,
        "enumerated_cases": per_output_verification[0]["enumerated_cases"] if len(per_output_verification) == 1 else total_enumerated,
        "compared_cases": verified_cases_val,
        "dont_care_cases": per_output_verification[0]["dont_care_cases"] if len(per_output_verification) == 1 else total_dcs,
        "verified_cases": verified_cases_val,
        "per_output_verification": per_output_verification,
        "verify_spec": {
            "var_to_net": dict(var_to_net),
            "input_pin_bindings": dict(input_pin_bindings),
            "outputs": [
                {
                    "net": po["net"],
                    "support_vars": list(po["support_vars"]),
                    "ones": list(po["ones"]),
                    "dcs": list(po["dcs"]),
                }
                for po in parsed_outputs
            ],
        },
        "equivalent": True,
    }
