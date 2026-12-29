"""Pure general-purpose netlist liveness, dead-gate reclamation, and structural logic reuse analysis.

100% Python stdlib, circuit-agnostic:
  - `analyze_liveness()`: conservative reverse-reachability analysis over combinational totem-pole gates.
    Never marks registers, latches, decoders, muxes, tri-state buffers, open-drain gates, peripherals,
    custom chips, combinational feedback SCCs, or any gate feeding an output/protected/pending root as dead.
  - `build_logic_index()`: discovers safe, reusable structural gates (inverters and commutative multi-input
    totem-pole gates) in the existing netlist for cross-call sharing without creating combinational loops.
  - `find_unused_alt_comb_devices()`: summarizes combinational devices remaining in inventory outside the
    basic totem-pole gate pool (e.g. open-drain gates, decoders, muxes) so failure reports stay honest.
"""

from __future__ import annotations

from typing import Any

import chips as chips_mod

# Standard stateless, single-output, deterministic totem-pole combinational gates
# eligible for automatic liveness/dead-cone analysis and structural reuse indexing.
PURE_TOTEM_GATES: dict[str, dict[str, Any]] = {
    "74HC04": {"kind": "NOT", "arity": 1, "in_pins": ("A",), "out_pin": "Y"},
    "74HC00": {"kind": "NAND", "arity": 2, "in_pins": ("A", "B"), "out_pin": "Y"},
    "74HC10": {"kind": "NAND", "arity": 3, "in_pins": ("A", "B", "C"), "out_pin": "Y"},
    "74HC20": {"kind": "NAND", "arity": 4, "in_pins": ("A", "B", "C", "D"), "out_pin": "Y"},
    "74HC08": {"kind": "AND", "arity": 2, "in_pins": ("A", "B"), "out_pin": "Y"},
    "74HC32": {"kind": "OR", "arity": 2, "in_pins": ("A", "B"), "out_pin": "Y"},
    "74HC86": {"kind": "XOR", "arity": 2, "in_pins": ("A", "B"), "out_pin": "Y"},
}

ALT_COMB_CHIPS: tuple[str, ...] = (
    "74HC01",
    "74HC03",
    "74HC12",
    "74HC138",
    "74HC151",
    "74HC153",
    "74HC125",
    "74HC126",
)


def extract_package_and_unit(comp: dict[str, Any], chip_def: dict[str, Any]) -> tuple[str, str]:
    """Share chips.split_comp_id() so physical package counting matches check_inventory() 100%."""
    cid = str(comp.get("id") or "").strip()
    unit = str(comp.get("unit") or "").strip().upper()
    units = chip_def.get("units") or {}
    if chip_def.get("category") == "peripheral" or len(units) <= 1:
        return cid, (unit or next(iter(units.keys()), "A"))
    phys_id, suffix = chips_mod.split_comp_id(cid)
    eff_unit = unit or suffix or next(iter(units.keys()), "A")
    return phys_id, eff_unit


def _tarjan_scc(nodes: list[str], adj: dict[str, set[str]]) -> list[list[str]]:
    index_counter = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    sccs: list[list[str]] = []

    def strongconnect(v: str) -> None:
        nonlocal index_counter
        indices[v] = index_counter
        lowlink[v] = index_counter
        index_counter += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(adj.get(v) or ()):
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])
        if lowlink[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            sccs.append(comp)

    for v in sorted(nodes):
        if v not in indices:
            strongconnect(v)
    return sccs


def _build_connectivity(
    netlist: dict[str, Any],
    *,
    exclude_components: set[str] | None = None,
) -> dict[str, Any]:
    excl = set(exclude_components or ())
    comps_raw = [c for c in (netlist.get("components") or []) if isinstance(c, dict) and c.get("id")]
    comps_by_id: dict[str, dict[str, Any]] = {}
    chip_by_cid: dict[str, str] = {}
    chip_def_by_cid: dict[str, dict[str, Any] | None] = {}
    for c in comps_raw:
        cid = str(c["id"]).strip()
        if not cid or cid in excl:
            continue
        comps_by_id[cid] = c
        ch = chips_mod.get_chip(str(c.get("chip") or ""))
        chip_def_by_cid[cid] = ch
        chip_by_cid[cid] = str(ch.get("name") or c.get("chip") or "") if ch else str(c.get("chip") or "")

    # Map nets -> drivers / consumers, and per-component input/output nets
    net_drivers: dict[str, list[tuple[str, str]]] = {}      # net -> [(cid, pin)]
    net_consumers: dict[str, list[tuple[str, str]]] = {}    # net -> [(cid, pin)]
    net_all_nodes: dict[str, list[str]] = {}
    comp_in_nets: dict[str, dict[str, str]] = {cid: {} for cid in comps_by_id}
    comp_out_nets: dict[str, dict[str, str]] = {cid: {} for cid in comps_by_id}
    multi_driver_nets: set[str] = set()
    open_drain_or_tristate_nets: set[str] = set()

    for net in (netlist.get("nets") or []):
        if not isinstance(net, dict):
            continue
        nm = str(net.get("name") or "").strip()
        if not nm:
            continue
        nodes = [str(x).strip() for x in (net.get("nodes") or []) if str(x).strip()]
        kept_nodes: list[str] = []
        for nd in nodes:
            if "." not in nd:
                kept_nodes.append(nd)
                continue
            cid, pn = nd.split(".", 1)
            if cid in excl:
                continue
            kept_nodes.append(nd)
            comp = comps_by_id.get(cid)
            ch = chip_def_by_cid.get(cid)
            if not comp or not ch:
                continue
            pi = chips_mod.resolve_pin(comp, pn)
            if not pi:
                continue
            canon_pin = str(pi["pin_name"])
            pdir = str(pi.get("dir") or "")
            otype = str(ch.get("output_type") or "totem")
            if pdir == "out":
                net_drivers.setdefault(nm, []).append((cid, canon_pin))
                comp_out_nets[cid][canon_pin] = nm
                if otype in ("open_drain", "open_collector", "tristate"):
                    open_drain_or_tristate_nets.add(nm)
            elif pdir == "inout":
                net_drivers.setdefault(nm, []).append((cid, canon_pin))
                net_consumers.setdefault(nm, []).append((cid, canon_pin))
                comp_in_nets[cid][canon_pin] = nm
                comp_out_nets[cid][canon_pin] = nm
                open_drain_or_tristate_nets.add(nm)
            else:
                net_consumers.setdefault(nm, []).append((cid, canon_pin))
                comp_in_nets[cid][canon_pin] = nm
        net_all_nodes[nm] = kept_nodes

    for nm, drvs in net_drivers.items():
        if len(drvs) > 1:
            multi_driver_nets.add(nm)

    # Pure-gate dependency graph (cid -> downstream pure-gate cid) for SCC / feedback detection
    pure_cids = [cid for cid, cname in chip_by_cid.items() if cname in PURE_TOTEM_GATES]
    pure_set = set(pure_cids)
    fwd_adj: dict[str, set[str]] = {cid: set() for cid in pure_cids}
    for cid in pure_cids:
        for out_nm in comp_out_nets[cid].values():
            for cons_cid, _ in net_consumers.get(out_nm, ()):
                if cons_cid in pure_set:
                    fwd_adj[cid].add(cons_cid)

    loop_cids: set[str] = set()
    for scc in _tarjan_scc(pure_cids, fwd_adj):
        if len(scc) > 1:
            loop_cids.update(scc)
        elif len(scc) == 1:
            v = scc[0]
            if v in fwd_adj.get(v, ()):
                loop_cids.add(v)

    return {
        "comps_by_id": comps_by_id,
        "chip_by_cid": chip_by_cid,
        "chip_def_by_cid": chip_def_by_cid,
        "net_drivers": net_drivers,
        "net_consumers": net_consumers,
        "net_all_nodes": net_all_nodes,
        "comp_in_nets": comp_in_nets,
        "comp_out_nets": comp_out_nets,
        "multi_driver_nets": multi_driver_nets,
        "open_drain_or_tristate_nets": open_drain_or_tristate_nets,
        "pure_set": pure_set,
        "loop_cids": loop_cids,
    }


def analyze_liveness(
    netlist: dict[str, Any] | None,
    *,
    protected_nets: set[str] | list[str] | None = None,
    protected_components: set[str] | list[str] | None = None,
    pending_targets: set[str] | list[str] | None = None,
    pending_inputs: set[str] | list[str] | None = None,
    exclude_components: set[str] | list[str] | None = None,
) -> dict[str, Any]:
    """Run conservative reverse-reachability liveness analysis on a netlist.

    Returns a structured LivenessReport identifying pure totem-pole combinational gates that cannot
    reach any live root (outputs, sequential/non-gate devices, protected/pending signals, or feedback loops).
    """
    if not isinstance(netlist, dict) or not (netlist.get("components") or []):
        return {
            "dead_components": [],
            "dead_cones": [],
            "reclaimable_units": {},
            "reclaimable_packages": {},
            "protected_components": [],
            "unsafe_regions": [],
            "recommendation": "none",
        }

    excl = {str(x).strip() for x in (exclude_components or ()) if str(x).strip()}
    conn = _build_connectivity(netlist, exclude_components=excl)
    comps_by_id = conn["comps_by_id"]
    chip_by_cid = conn["chip_by_cid"]
    chip_def_by_cid = conn["chip_def_by_cid"]
    net_drivers = conn["net_drivers"]
    net_consumers = conn["net_consumers"]
    comp_in_nets = conn["comp_in_nets"]
    comp_out_nets = conn["comp_out_nets"]
    pure_set = conn["pure_set"]
    loop_cids = conn["loop_cids"]
    multi_driver_nets = conn["multi_driver_nets"]
    open_drain_or_tristate_nets = conn["open_drain_or_tristate_nets"]

    # Gather live roots conservatively (case-insensitive net matching against existing net names!)
    live_nets: set[str] = set()
    live_comps: set[str] = set()
    unsafe_regions: list[dict[str, Any]] = []
    net_by_upper: dict[str, list[str]] = {}
    for nm in conn["net_all_nodes"]:
        net_by_upper.setdefault(nm.upper(), []).append(nm)

    def _add_live_net(raw_nm: str) -> None:
        s = str(raw_nm or "").strip()
        if not s:
            return
        live_nets.add(s)
        for matched in net_by_upper.get(s.upper(), ()):
            live_nets.add(matched)

    for out_port in (netlist.get("outputs") or []):
        if isinstance(out_port, dict) and out_port.get("net"):
            _add_live_net(str(out_port["net"]))

    for nm in (protected_nets or ()):
        _add_live_net(str(nm))

    for nm in (pending_inputs or ()):
        _add_live_net(str(nm))

    for tgt in (pending_targets or ()):
        s = str(tgt).strip()
        if "." in s:
            tcid = s.split(".", 1)[0]
            if tcid in comps_by_id:
                live_comps.add(tcid)
        elif s:
            _add_live_net(s)

    for cid in (protected_components or ()):
        s = str(cid).strip()
        if s in comps_by_id:
            live_comps.add(s)

    # Every non-pure-gate component is a conservative live root (sequential, peripheral, decoder, mux, open-drain, custom, etc.)
    for cid in comps_by_id:
        if cid not in pure_set:
            live_comps.add(cid)

    # Combinational feedback loops and gates touching multi-driver/open-drain/tristate nets are conservatively protected
    if loop_cids:
        live_comps.update(loop_cids)
        unsafe_regions.append({
            "kind": "combinational_feedback_loop",
            "components": sorted(loop_cids),
        })

    for cid in pure_set:
        out_nets = set(comp_out_nets[cid].values())
        if out_nets & (multi_driver_nets | open_drain_or_tristate_nets):
            live_comps.add(cid)
            unsafe_regions.append({
                "kind": "shared_or_special_driver_net",
                "components": [cid],
                "nets": sorted(out_nets & (multi_driver_nets | open_drain_or_tristate_nets)),
            })

    # Reverse-reachability BFS from live_comps & live_nets
    work_nets = list(live_nets)
    work_comps = list(live_comps)
    seen_nets = set(live_nets)
    seen_comps = set(live_comps)

    while work_comps or work_nets:
        while work_comps:
            cid = work_comps.pop()
            for in_nm in comp_in_nets.get(cid, {}).values():
                if in_nm and in_nm not in seen_nets:
                    seen_nets.add(in_nm)
                    work_nets.append(in_nm)
        while work_nets:
            nm = work_nets.pop()
            for drv_cid, _ in net_drivers.get(nm, ()):
                if drv_cid not in seen_comps:
                    seen_comps.add(drv_cid)
                    work_comps.append(drv_cid)

    dead_set = {cid for cid in pure_set if cid not in seen_comps}
    dead_components = sorted(dead_set)

    # Group dead components into dead cones rooted at dead gates with zero live/dead consumers (sinks)
    dead_cones: list[dict[str, Any]] = []
    if dead_set:
        dead_sinks: list[str] = []
        for cid in dead_components:
            out_nm = next(iter(comp_out_nets.get(cid, {}).values()), "")
            cons_cids = {c for c, _ in net_consumers.get(out_nm, ())} if out_nm else set()
            if not (cons_cids & dead_set):
                dead_sinks.append(cid)
        if not dead_sinks:
            dead_sinks = list(dead_components)
        for sink in dead_sinks:
            cone: set[str] = {sink}
            q = [sink]
            while q:
                cur = q.pop()
                for in_nm in comp_in_nets.get(cur, {}).values():
                    for drv_cid, _ in net_drivers.get(in_nm, ()):
                        if drv_cid in dead_set and drv_cid not in cone:
                            cone.add(drv_cid)
                            q.append(drv_cid)
            out_nm = next(iter(comp_out_nets.get(sink, {}).values()), "")
            dead_cones.append({
                "root": sink,
                "root_chip": chip_by_cid.get(sink, ""),
                "root_out_net": out_nm,
                "components": sorted(cone),
                "size": len(cone),
            })

    # Reclaimable units & full-package releases
    reclaimable_units: dict[str, int] = {}
    for cid in dead_components:
        cname = chip_by_cid.get(cid, "")
        reclaimable_units[cname] = reclaimable_units.get(cname, 0) + 1

    pkg_live_units: dict[tuple[str, str], int] = {}
    pkg_dead_units: dict[tuple[str, str], int] = {}
    for cid, comp in comps_by_id.items():
        ch = chip_def_by_cid.get(cid)
        if not ch:
            continue
        cname = str(ch.get("name") or "")
        pkg_base, _ = extract_package_and_unit(comp, ch)
        key = (cname, pkg_base)
        if cid in dead_set:
            pkg_dead_units[key] = pkg_dead_units.get(key, 0) + 1
        else:
            pkg_live_units[key] = pkg_live_units.get(key, 0) + 1

    reclaimable_packages: dict[str, list[str]] = {}
    for (cname, pkg_base), d_cnt in sorted(pkg_dead_units.items()):
        if d_cnt > 0 and pkg_live_units.get((cname, pkg_base), 0) == 0:
            reclaimable_packages.setdefault(cname, []).append(pkg_base)

    protected_pure = sorted(cid for cid in pure_set if cid in seen_comps and cid in (set(protected_components or ()) | loop_cids))

    return {
        "dead_components": dead_components,
        "dead_cones": dead_cones,
        "reclaimable_units": reclaimable_units,
        "reclaimable_packages": reclaimable_packages,
        "protected_components": protected_pure,
        "unsafe_regions": unsafe_regions,
        "recommendation": "reclaim_dead_gates" if dead_components else "none",
    }


def build_logic_index(
    netlist: dict[str, Any] | None,
    *,
    excluded_components: set[str] | list[str] | None = None,
    protected_output_nets: set[str] | list[str] | None = None,
) -> dict[str, Any]:
    """Index existing, safe, single-driver totem-pole gates for cross-call structural reuse.

    Returns:
      - `inv_by_net`: {src_net: {"out_net": ..., "comp_id": ..., "chip": ..., "comp": ...}}
      - `gate_by_key`: {(kind, tuple(sorted(eff_inputs))): {"out_net": ..., "comp_id": ..., "chip": ..., "comp": ...}}
      - `reusable_signals`: compact human-readable list for diagnostics/rescue payloads
    """
    if not isinstance(netlist, dict) or not (netlist.get("components") or []):
        return {"inv_by_net": {}, "gate_by_key": {}, "reusable_signals": []}

    excl = {str(x).strip() for x in (excluded_components or ()) if str(x).strip()}
    prot_outs = {str(x).strip().upper() for x in (protected_output_nets or ()) if str(x).strip()}
    conn = _build_connectivity(netlist, exclude_components=excl)
    comps_by_id = conn["comps_by_id"]
    chip_by_cid = conn["chip_by_cid"]
    comp_in_nets = conn["comp_in_nets"]
    comp_out_nets = conn["comp_out_nets"]
    multi_driver_nets = conn["multi_driver_nets"]
    open_drain_or_tristate_nets = conn["open_drain_or_tristate_nets"]
    loop_cids = conn["loop_cids"]

    # Exclude any gate whose output net is driven by an excluded component or touches a protected output net
    inv_by_net: dict[str, dict[str, Any]] = {}
    gate_by_key: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
    reusable_signals: list[dict[str, Any]] = []

    for cid in sorted(comps_by_id.keys()):
        cname = chip_by_cid.get(cid, "")
        spec = PURE_TOTEM_GATES.get(cname)
        if not spec or cid in loop_cids:
            continue
        in_map = comp_in_nets.get(cid, {})
        out_map = comp_out_nets.get(cid, {})
        out_nm = out_map.get(spec["out_pin"])
        if not out_nm or out_nm in ("VCC", "GND"):
            continue
        if out_nm in multi_driver_nets or out_nm in open_drain_or_tristate_nets:
            continue
        if out_nm.upper() in prot_outs:
            continue
        # Require all input pins of the gate to be wired to real nets (no floating inputs!)
        in_pins = spec["in_pins"]
        if any(p not in in_map or not in_map[p] for p in in_pins):
            continue
        in_nets = [in_map[p] for p in in_pins]
        if any(nm.upper() in prot_outs for nm in in_nets):
            continue
        # Avoid self-loop
        if out_nm in in_nets:
            continue

        kind = spec["kind"]
        entry = {
            "out_net": out_nm,
            "comp_id": cid,
            "chip": cname,
            "comp": comps_by_id[cid],
            "in_map": dict(in_map),
            "out_pin": spec["out_pin"],
        }

        # Detect equivalent inverters: NOT(x), NAND(x,x,...VCC), XOR(x,VCC)
        inv_src: str | None = None
        if kind == "NOT":
            if in_nets[0] not in ("VCC", "GND"):
                inv_src = in_nets[0]
        elif kind == "NAND":
            non_vcc = [x for x in in_nets if x != "VCC"]
            if non_vcc and all(x != "GND" for x in non_vcc) and len(set(non_vcc)) == 1:
                inv_src = non_vcc[0]
        elif kind == "XOR":
            if len(in_nets) == 2:
                if in_nets[0] == "VCC" and in_nets[1] not in ("VCC", "GND"):
                    inv_src = in_nets[1]
                elif in_nets[1] == "VCC" and in_nets[0] not in ("VCC", "GND"):
                    inv_src = in_nets[0]

        if inv_src is not None:
            if inv_src not in inv_by_net:
                inv_by_net[inv_src] = entry
                reusable_signals.append({
                    "expr": f"~{inv_src}",
                    "net": out_nm,
                    "driver": f"{cid}.{spec['out_pin']}",
                    "chip": cname,
                })
            continue

        # Index commutative multi-input gates (NAND / AND / OR / XOR) with >= 2 distinct non-constant inputs
        if kind in ("NAND", "AND"):
            if any(x == "GND" for x in in_nets):
                continue
            eff = sorted(set(x for x in in_nets if x != "VCC"))
        elif kind in ("OR", "XOR"):
            if kind == "OR" and any(x == "VCC" for x in in_nets):
                continue
            if kind == "XOR" and any(x == "VCC" for x in in_nets):
                continue
            eff = sorted(set(x for x in in_nets if x != "GND"))
        else:
            eff = []

        if len(eff) >= 2:
            gkey = (kind, tuple(eff))
            if gkey not in gate_by_key:
                gate_by_key[gkey] = entry
                reusable_signals.append({
                    "expr": f"{kind}({', '.join(eff)})",
                    "net": out_nm,
                    "driver": f"{cid}.{spec['out_pin']}",
                    "chip": cname,
                })

    return {
        "inv_by_net": inv_by_net,
        "gate_by_key": gate_by_key,
        "reusable_signals": reusable_signals[:24],
    }


def collect_forward_pure_gates(
    netlist: dict[str, Any] | None,
    seed_components: set[str] | list[str],
) -> set[str]:
    """Return all pure totem-pole gates reachable forward from `seed_components` (inclusive).

    Used to exclude any gate whose inputs are about to be rewired (e.g. via move_targets)
    AND its entire downstream combinational cone from cross-call logic reuse indexing.
    """
    if not isinstance(netlist, dict) or not seed_components:
        return set()
    conn = _build_connectivity(netlist)
    pure_set = conn["pure_set"]
    comp_out_nets = conn["comp_out_nets"]
    net_consumers = conn["net_consumers"]

    visited: set[str] = set()
    q: list[str] = []
    for raw_cid in seed_components:
        cid = str(raw_cid or "").strip()
        if cid in pure_set and cid not in visited:
            visited.add(cid)
            q.append(cid)
    while q:
        cur = q.pop()
        for out_nm in comp_out_nets.get(cur, {}).values():
            for cons_cid, _ in net_consumers.get(out_nm, ()):
                if cons_cid in pure_set and cons_cid not in visited:
                    visited.add(cons_cid)
                    q.append(cons_cid)
    return visited


def find_unused_alt_comb_devices(
    netlist: dict[str, Any] | None,
    inventory_limits: dict[str, int | None],
) -> list[dict[str, Any]]:
    """List combinational chips with available inventory outside the standard totem-pole gate pool."""
    comps = (netlist.get("components") or []) if isinstance(netlist, dict) else []
    used_pkgs: dict[str, set[str]] = {}
    for comp in comps:
        if not isinstance(comp, dict):
            continue
        ch = chips_mod.get_chip(str(comp.get("chip") or ""))
        if not ch:
            continue
        cname = str(ch.get("name") or "")
        pkg, _ = extract_package_and_unit(comp, ch)
        used_pkgs.setdefault(cname, set()).add(pkg)

    out: list[dict[str, Any]] = []
    for cname in ALT_COMB_CHIPS:
        ch = chips_mod.get_chip(cname)
        if not ch:
            continue
        lim = inventory_limits.get(cname)
        used_cnt = len(used_pkgs.get(cname) or ())
        if lim is None:
            rem = 999
        else:
            rem = max(0, int(lim) - used_cnt)
        if rem > 0:
            out.append({
                "chip": cname,
                "remaining_packages": rem,
                "category": str(ch.get("category") or ""),
                "output_type": str(ch.get("output_type") or "totem"),
                "summary": str(ch.get("function_summary") or "").split("，")[0][:40],
            })
    return out
