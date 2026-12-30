"""Inventory-aware sequential module patches and isolated physical counter checks."""

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

import chips
import comb_synth
import logic_verifier
import simulator


class ModuleError(ValueError):
    def __init__(self, message, code="INVALID_PARAM"):
        super().__init__(message)
        self.code = code


def _name(value):
    if not isinstance(value, str) or not value or value.strip() != value or any(ch.isspace() for ch in value):
        raise ModuleError(f"无效名称: {value!r}")
    return value


@dataclass(frozen=True)
class Port:
    net: str
    active: int


def _port(args, key, default):
    spec = args.get(key)
    if spec is None:
        return None
    if not isinstance(spec, dict) or set(spec) - {"net", "active_level"}:
        raise ModuleError(f"{key} 需要 net 和可选 active_level")
    level = spec.get("active_level", default)
    if type(level) is not int or level not in (0, 1):
        raise ModuleError(f"{key}.active_level 必须为 0 或 1")
    return Port(_name(spec.get("net")), level)


class Wiring:
    def __init__(self, draft, label):
        if not isinstance(label, str):
            raise ModuleError("label 必须是字符串")
        self.label = label
        self.cn = simulator._CompiledNetlist(draft or {})
        self.ids = {chips.split_comp_id(item["id"])[0].upper() for item in self.cn.netlist["components"]}
        self.components = []
        self.inputs = []
        self.nodes = defaultdict(list)
        self.reserved = set()

    def add(self, cid, chip):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", _name(cid)):
            raise ModuleError(f"无效器件 ID: {cid}")
        base, suffix = chips.split_comp_id(cid)
        if base.upper() in self.ids:
            raise ModuleError(f"器件或封装 {cid} 已存在", "COMPONENT_EXISTS")
        if suffix and suffix != "A":
            raise ModuleError(f"{chip} 只有 A 单元")
        self.ids.add(base.upper())
        self.components.append({"id": cid, "chip": chip, "unit": "A", "label": self.label})
        return cid

    def connect(self, net, *nodes):
        if net in ("VCC", "GND") or net in self.cn.inputs or any(item["name"] == net for item in self.inputs):
            if net not in self.nodes[net] and self.cn.node_to_net.get(net, net) == net:
                self.nodes[net].append(net)
        self.nodes[net].extend(nodes)

    def driven(self, net):
        return any(node in self.cn.inputs or self.cn.pin_meta.get(node, {}).get("dir") in ("out", "inout")
                   for node in self.cn.net_nodes.get(net, []))

    def source(self, name, *, display=False):
        net = self.cn.node_to_net.get(_name(name), name)
        if display:
            pwr = chips.normalize_power_name(net)
            if pwr:
                return pwr
            if net in self.cn.net_nodes:
                return net
        if not self.driven(net) or net in ("VCC", "GND"):
            raise ModuleError(f"{name} 不存在或无驱动，请先声明输入或连接驱动器")
        return net

    def output(self, name):
        if ("." in _name(name) or chips.normalize_power_name(name) or name in self.cn.inputs
                or self.driven(name) or name in self.reserved or name in self.nodes):
            raise ModuleError(f"输出网络冲突: {name}")
        self.reserved.add(name)
        return name

    def internal(self, name):
        while name in self.cn.net_nodes or name in self.reserved or name in self.nodes:
            name += "_"
        return self.output(name)

    def patch(self):
        return {"add_inputs": self.inputs, "add_components": list(self.components),
                "connect": [{"net": net, "nodes": nodes} for net, nodes in self.nodes.items()]}


def _display(wire, args):
    decoder = wire.add(args.get("decoder_id"), "74HC48")
    display = wire.add(args.get("display_id"), "SEG7_CC")
    bits = args.get("bcd_nets")
    if not isinstance(bits, list) or not 1 <= len(bits) <= 4:
        raise ModuleError("bcd_nets 需要 1..4 位，低位在前")
    prefix = args.get("seg_prefix", "")
    if not isinstance(prefix, str):
        raise ModuleError("seg_prefix 必须是字符串")
    prefix = prefix or f"{display}_"
    for pin, net in zip("ABCD", bits + ["GND"] * (4 - len(bits))):
        wire.connect(wire.source(net, display=True), f"{decoder}.{pin}")
    for key, pin, default in (("lt_net", f"{decoder}.LT_N", "VCC"), ("rbi_net", f"{decoder}.RBI_N", "VCC"),
                              ("dp_net", f"{display}.dp", "GND")):
        wire.connect(wire.source(args.get(key, default), display=True), pin)
    wire.connect("GND", f"{display}.COM")
    for pin in "abcdefg":
        wire.connect(wire.output(prefix + pin), f"{decoder}.{pin}", f"{display}.{pin}")


def _bounds(args):
    low, high, modulus = args.get("start_value", 0), args.get("end_value"), args.get("modulus")
    if type(low) is not int or any(type(value) is not int for value in (high, modulus) if value is not None):
        raise ModuleError("计数范围和模数必须为整数")
    if high is None:
        if modulus is None:
            raise ModuleError("需要 modulus 或 end_value")
        high = low + modulus - 1
    if not 0 <= low < high <= 15 or modulus not in (None, high - low + 1):
        raise ModuleError("需要 0 <= start_value < end_value <= 15 且模数与范围一致")
    return low, high


def _equals(value):
    return "(" + " & ".join(f"Q{bit}" if value & (1 << bit) else f"~Q{bit}" for bit in range(4)) + ")"


def _counter(wire, args):
    chip = args.get("chip")
    if chip not in ("74HC161", "74HC191"):
        raise ModuleError("chip 必须为 74HC161 或 74HC191")
    cid = wire.add(args.get("id"), chip)
    is161 = chip == "74HC161"
    low, high = _bounds(args)
    direction = args.get("direction", "up")
    if direction not in ("up", "down") or (is161 and direction == "down"):
        raise ModuleError(f"{chip} 不支持该计数方向", "UNSUPPORTED_DIRECTION")
    sequence = list(range(low, high + 1))
    if direction == "down":
        sequence.reverse()
    mode = args.get("reset_mode", "auto")
    if mode == "auto":
        mode = "sync_load" if is161 else "async_load"
    full = len(sequence) == 16
    if is161 and not (mode == "sync_load" or (mode == "async_clear" and not low and not full)):
        raise ModuleError("74HC161 支持 sync_load，或从零开始且模数小于 16 的 async_clear")
    if not is161 and mode != "async_load":
        raise ModuleError("74HC191 使用异步 LOAD_N，请用 async_load")

    clock = _name(args.get("clk_net", "CLK"))
    if (clock.upper() == "CLK" and clock not in wire.cn.net_nodes
            and not any(item["kind"] == "clock" for item in wire.cn.inputs.values())):
        clock = "CLK"
        wire.inputs.append({"name": clock, "kind": "clock", "default": 0})
    else:
        clock = wire.source(clock)
    wire.connect(clock, f"{cid}.CLK")
    enable = _port(args, "enable_in", int(is161))
    reset = _port(args, "ext_reset", 0)
    carry = _port(args, "carry_out", 1)
    if enable:
        enable = Port(wire.source(enable.net), enable.active)
    if reset:
        reset = Port(wire.source(reset.net), reset.active)
    controls = [clock] + [port.net for port in (enable, reset) if port]
    if len(set(controls)) != len(controls):
        raise ModuleError("时钟、使能和复位需要独立网络")
    q_nets = args.get("q_nets", [f"{cid}_Q{bit}" for bit in range(4)])
    if not isinstance(q_nets, list) or len(q_nets) != 4:
        raise ModuleError("q_nets 需要 4 位，低位在前")
    preset = sequence[0] if not full or reset else 0
    for bit, net in enumerate(q_nets):
        wire.connect(wire.output(net), f"{cid}.Q{bit}")
        wire.connect("VCC" if preset & (1 << bit) else "GND", f"{cid}.D{bit}")
    if carry:
        wire.output(carry.net)

    outputs = []
    variables = {f"Q{bit}": net for bit, net in enumerate(q_nets)}

    def drive(pin, expr):
        net = wire.internal(f"{cid}_{pin}")
        outputs.append({"net": net, "expr": expr})
        return net

    enabled = "EN" if enable and enable.active else "~EN"
    en_net = "VCC" if is161 else "GND"
    if enable:
        variables["EN"] = enable.net
        en_net = enable.net if enable.active == int(is161) else drive("ENABLE", "~EN")
    if is161:
        wire.connect(en_net, f"{cid}.ENP", f"{cid}.ENT")
    else:
        wire.connect(en_net, f"{cid}.CTEN_N")
        wire.connect("VCC" if direction == "down" else "GND", f"{cid}.D_U")

    terminal = _equals(sequence[-1])
    if enable:
        terminal = f"({terminal} & {enabled})"
    invalid = [_equals(value) for value in range(16) if not low <= value <= high]
    reload_terms = invalid + ([terminal] if mode == "sync_load" and not full else [])
    feedback = "LD_N" if mode == "sync_load" else "CLR_N" if is161 else "LOAD_N"
    reset_pin = "CLR_N" if is161 and low == 0 else feedback
    if reset:
        variables["RST"] = reset.net
    for pin in (("CLR_N", "LD_N") if is161 else ("LOAD_N",)):
        terms = list(reload_terms) if pin == feedback else []
        if reset and pin == reset_pin:
            if not terms and reset.active == 0:
                wire.connect(reset.net, f"{cid}.{pin}")
                continue
            terms.append("RST" if reset.active else "~RST")
        wire.connect(drive(pin, "~(" + " | ".join(terms) + ")") if terms else "VCC", f"{cid}.{pin}")
    if carry:
        if full and is161 and carry.active:
            wire.connect(carry.net, f"{cid}.RCO")
        else:
            outputs.append({"net": carry.net, "expr": terminal if carry.active else "~" + terminal})
    return outputs, variables, CounterCheck(clock, enable, reset, carry, q_nets, sequence, mode)


def _require(condition, message):
    if not condition:
        raise ModuleError(message, "SEQ_SELF_VERIFY_FAILED")


@dataclass
class CounterCheck:
    clock: str
    enable: Port | None
    reset: Port | None
    carry: Port | None
    q_nets: list[str]
    sequence: list[int]
    mode: str

    def isolate(self, candidate, ids):
        controls = {}
        if self.enable:
            controls[self.enable.net] = self.enable.active
        if self.reset:
            controls[self.reset.net] = 1 - self.reset.active
        inputs = [{"name": self.clock, "kind": "clock", "default": 0}]
        inputs.extend({"name": name, "kind": "signal", "default": value} for name, value in controls.items())
        ports = {self.clock, *controls, "GND", "VCC"}
        stop_nets = ports | set(self.q_nets)
        cn_cand = simulator._CompiledNetlist(candidate)
        keep_ids = set(ids)
        queue = list(keep_ids)
        while queue:
            cid = queue.pop()
            comp = cn_cand.comps.get(cid)
            if not comp:
                continue
            unit_pins = cn_cand.comp_chips[cid]["units"][comp["unit"]]
            for pname, pmeta in unit_pins.items():
                if pmeta.get("dir") != "in":
                    continue
                net = cn_cand.get_pin_net(cid, pname)
                if not net or net in stop_nets:
                    continue
                for nd in cn_cand.net_nodes.get(net, []):
                    if "." not in nd:
                        continue
                    src_cid = nd.split(".", 1)[0]
                    if src_cid in keep_ids or src_cid not in cn_cand.comp_chips:
                        continue
                    if cn_cand.pin_meta.get(nd, {}).get("dir") == "out" and cn_cand.comp_chips[src_cid].get("category") == "gate":
                        keep_ids.add(src_cid)
                        queue.append(src_cid)
        nets = []
        for item in candidate["nets"]:
            name = item["name"]
            nodes = [node for node in item["nodes"] if "." in node and node.split(".")[0] in keep_ids]
            if nodes:
                nets.append({"name": name, "nodes": nodes + ([name] if name in ports else [])})
        outputs = [{"name": f"Q{bit}", "net": name} for bit, name in enumerate(self.q_nets)]
        if self.carry:
            outputs.append({"name": "CARRY", "net": self.carry.net})
        return {"inputs": inputs, "outputs": outputs, "nets": nets,
                "components": [item for item in candidate["components"] if item["id"] in keep_ids]}

    def verify(self, candidate, ids):
        circuit = self.isolate(candidate, ids)
        erc = simulator.check_erc(circuit)
        _require(erc["ok"], f"独立模块 ERC 失败: {erc['errors'][:3]}")
        period = len(self.sequence)
        warmup = int(self.sequence[0] != 0 and (self.mode == "sync_load" or self.sequence[-1] == 0))

        def run(count, vectors=None):
            result = simulator.simulate_netlist(circuit, cycles=count, reset_cycles=0, vectors=vectors,
                                                check_self_start=vectors is None)
            _require(result.get("ok") and len(result.get("states", [])) == count, "独立模块未收敛")
            return result

        def check(row, expected, enabled=True):
            outputs = row["outputs"]
            actual = "".join(str(outputs[f"Q{bit}"]) for bit in reversed(range(4)))
            _require(actual == f"{expected:04b}", f"cycle={row['cycle']} Q={actual}, 期望 {expected:04b}")
            if self.carry:
                active = enabled and expected == self.sequence[-1]
                level = self.carry.active if active else 1 - self.carry.active
                _require(outputs["CARRY"] == level, f"cycle={row['cycle']} 进位极性或时刻错误")

        result = run(warmup + period + 2)
        for idx, row in enumerate(result["states"][warmup:]):
            check(row, self.sequence[idx % period])
        _require(result["cycle_info"]["period"] == period, "周期错误")
        startup = result.get("self_start") or {}
        _require(startup.get("is_self_starting") is True and startup.get("exhaustive")
                 and startup.get("states_checked") == 16, "未通过全部 16 态自启动检查")
        if self.enable:
            terminal_tick = warmup + period - 1
            vectors = [{}] * terminal_tick + [{self.enable.net: 1 - self.enable.active}] * 2 + [{}] * 2
            rows = run(len(vectors), vectors)["states"]
            for row in rows[-4:-2]:
                check(row, self.sequence[-1], False)
            check(rows[-2], self.sequence[-1])
            check(rows[-1], self.sequence[0])
        if self.reset:
            vectors = [{}] * (warmup + 1) + [{self.reset.net: self.reset.active}] * 2
            rows = run(len(vectors), vectors)["states"]
            check(rows[-1], self.sequence[0])
        return {"period": period, "is_self_starting": True, "states_checked": 16,
                "hold_checked": bool(self.enable), "reset_checked": bool(self.reset), "carry_checked": bool(self.carry)}


def _divider_phases(period, high):
    """Map a rectangular waveform on a half-cycle grid to registered intervals.

    The rising-edge DFF decodes the old count; the falling-edge DFF sees
    the incremented count. The clock is never gated with a state decode.
    """
    modulus = period if period % 2 else period // 2
    invert = (period % 2 and high % 2) or high == 1
    width = period - high if invert else high
    active = range(width // 2)
    if period % 2:
        # Two pulses per lap, staggered by exactly one odd half-cycle period.
        offset = (period + 1) // 2
        falling = range(offset, offset + len(active))
    elif width % 2:
        # Extend the positive-edge pulse by a half-cycle using an overlapping copy.
        falling = range(1, 1 + len(active))
    else:
        falling = range(0)
    return modulus, list(active), list(falling), bool(invert)


def _divider(wire, draft, args, inventory, apply_patch):
    """Synthesize a physical, resettable single-stage divider; never certify the session."""
    extra = set(args) - {"kind", "id", "chip", "divisor", "duty_cycle", "output", "clk_net",
                         "reset_n_net", "label", "base_rev", "apply", "validate", "auto_sim"}
    if extra:
        raise ModuleError("frequency_divider 不接受这些参数：" + ", ".join(sorted(extra)))
    if args.get("chip", "74HC161") != "74HC161":
        raise ModuleError("frequency_divider 使用 74HC161 同步装载计数器")
    plan = logic_verifier.analyze_timing_plan(args.get("divisor"), duty_cycle=args.get("duty_cycle"))
    if not plan["ok"]:
        raise ModuleError(plan["error"])
    period = plan["half_cycles_per_period"]
    if plan["recommended_state_modulus"] > 16:
        raise ModuleError("所需模数超过单片 74HC161 的 16 个状态，请改用多级计数和译码", "STAGE_LIMIT")
    if plan["exact_half_cycle_duty_achievable"] is False:
        raise ModuleError(plan["subgoals"][-1]["goal"], "DUTY_NOT_REPRESENTABLE")
    high = plan.get("high_half_cycles_per_period", period // 2)
    modulus, rise, fall, invert = _divider_phases(period, high)

    def port_name(key, default):
        net = _name(args.get(key, default))
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", net) or chips.normalize_power_name(net):
            raise ModuleError(f"{key} 需要独立的非电源信号名")
        return net

    existing = wire.cn.netlist["inputs"]
    clocks = [p["name"] for p in existing if p["kind"] == "clock"]
    resets = [p["name"] for p in existing if p["kind"] == "reset_n"]
    clock = port_name("clk_net", clocks[0] if clocks else "CLK")
    reset = port_name("reset_n_net", resets[0] if len(resets) == 1 else "RST_N")
    output = port_name("output", "OUT")
    if len({clock, reset, output}) != 3 or (clocks and clocks != [clock]):
        raise ModuleError("分频器需要独立的时钟、低有效复位和输出，且整板只能有一个主时钟")
    ports = {p["name"] for p in wire.cn.netlist["outputs"]}
    for name, kind, default in ((clock, "clock", 0), (reset, "reset_n", 1)):
        if name in wire.cn.inputs:
            if wire.cn.inputs[name]["kind"] != kind or name in ports:
                raise ModuleError(f"{name} 必须是 {kind} 输入")
        else:
            if name in wire.cn.net_nodes or name in ports:
                raise ModuleError(f"已有网络 {name} 不能改为 {kind} 输入")
            wire.inputs.append({"name": name, "kind": kind, "default": default})
        wire.reserved.add(name)
    if output in ports or output in wire.cn.net_nodes:
        raise ModuleError(f"输出 {output} 已存在，请换名或先移除旧电路", "OUTPUT_EXISTS")
    wire.output(output)
    first_free = next(i for i in range(1, len(wire.ids) + 2) if f"U{i}" not in wire.ids)
    cid = wire.add(args.get("id", f"U{first_free}"), "74HC161")
    allocator = comb_synth._GateAllocator(wire.cn.netlist["components"] + wire.components,
                                         inventory, set(wire.cn.net_nodes))

    def gate(*choices):
        for chip in choices:
            unit = allocator.alloc_unit(chip, wire.label)
            if unit is not None:
                wire.components.append(unit)
                return unit["id"], chip
        raise ModuleError("缺少可用单元：" + " / ".join(choices), "INSUFFICIENT_INVENTORY")

    def inverter(src, dst):
        inv, ic = gate("74HC04", "74HC00", "74HC86")
        wire.connect(src, inv + ".A")
        if ic != "74HC04":
            wire.connect(src if ic == "74HC00" else "VCC", inv + ".B")
        wire.connect(dst, inv + ".Y")

    wire.connect(clock, cid + ".CLK")
    wire.connect(reset, cid + ".CLR_N")
    wire.connect("VCC", cid + ".ENP", cid + ".ENT")
    variables, decodes = {}, []
    for i in range(4):
        bit = f"Q{i}"
        variables[bit] = wire.internal(f"{cid}_{bit}")
        wire.connect(variables[bit], f"{cid}.{bit}")
        wire.connect("GND", f"{cid}.D{i}")

    def decoder(pin, states, negative=False):
        net = wire.internal(f"{cid}_DEC{len(decodes)}")
        expr = " | ".join(_equals(s) for s in states)
        decodes.append({"net": net, "expr": f"~({expr})" if negative else expr})
        wire.connect(net, pin)

    if modulus == 16:
        wire.connect("VCC", cid + ".LD_N")
    else:
        decoder(cid + ".LD_N", [modulus - 1], True)
    ffs = []
    for states in (rise, fall):
        if not states:
            continue
        ff, _ = gate("74HC74")
        decoder(ff + ".D", states)
        wire.connect("VCC", ff + ".PRE_N")
        wire.connect(reset, ff + ".CLR_N")
        if not ffs:
            wire.connect(clock, ff + ".CLK")
        else:
            nclk = wire.internal(f"{cid}_NCLK")
            inverter(clock, nclk)
            wire.connect(nclk, ff + ".CLK")
        ffs.append(ff)
    if len(ffs) == 1:
        wire.connect(output, ffs[0] + (".Q_N" if invert else ".Q"))
    else:
        merge, ic = gate("74HC00", "74HC32")
        for ff, pin in zip(ffs, ("A", "B")):
            wire.connect(wire.internal(f"{cid}_P{pin}"), ff + (".Q_N" if ic == "74HC00" else ".Q"),
                         f"{merge}.{pin}")
        merged = wire.internal(f"{cid}_PULSE") if invert else output
        wire.connect(merged, merge + ".Y")
        if invert:
            inverter(merged, output)

    patch = wire.patch()
    patch["add_outputs"] = [{"name": output, "net": output}]
    base, _ = apply_patch(draft, patch)
    # Invalid states either synchronously load zero or advance to overflow.
    # Only reachable states constrain the minimized registered decodes.
    invalid = " | ".join(_equals(s) for s in range(modulus, 16))
    synth = comb_synth.synthesize_combinational_block(
        base, outputs_spec=decodes, input_map=variables, inventory_limits=inventory,
        dont_cares_expr=invalid or None)
    if not synth.get("ok"):
        return None, synth
    patch["add_components"].extend(synth["added_components"])
    patch["connect"].extend(synth["connect_nets"])
    candidate, _ = apply_patch(draft, patch)
    cycles = max(16, 4 * modulus)
    sim = simulator.simulate_netlist(candidate, mode="seq", cycles=cycles, reset_cycles=1)
    wave = (sim.get("half_cycle_sequences") or {}).get(output, "")
    expected = ("1" * high + "0" * (period - high))
    if (not sim.get("ok") or not sim.get("converged", True) or len(wave) != 2 * cycles
            or wave[:period] not in expected * 2 or wave[period:] != wave[:-period]):
        raise ModuleError("分频器候选未通过整板半拍自检，请检查现有电路和复位输入", "SELF_CHECK_FAILED")
    details = {
        "output": output, "clk_net": clock, "reset_n_net": reset,
        "counter_id": cid, "modulus": modulus, "divisor": plan["divisor"],
        "phase_decode": {"rising_old_count": rise, "falling_new_count": fall, "invert": invert},
        "high_half_cycles": high, "period_half_cycles": period,
        "self_verification": {"check": "divider_waveform", "cycles": cycles, "waveform": wave[:2*period]},
    }
    return patch, details


def build_seq_module(draft, args: dict[str, Any], inventory, apply_patch):
    """Return an uncommitted patch; use the application's pure patch interpreter for verification."""
    wire = Wiring(draft, args.get("label", ""))
    if args.get("kind") == "frequency_divider":
        return _divider(wire, draft, args, inventory, apply_patch)
    if args.get("kind") == "display_driver":
        _display(wire, args)
        return wire.patch(), {"self_verification": {"check": "wiring_erc"}}
    if args.get("kind") != "counter_stage":
        raise ModuleError("kind 请使用 counter_stage、frequency_divider 或 display_driver")
    outputs, variables, counter = _counter(wire, args)
    patch = wire.patch()
    details = {"q_nets": counter.q_nets, "reset_mode": counter.mode}
    if counter.carry:
        details["carry_out_net"] = counter.carry.net
    reused = set()
    if outputs:
        base, _ = apply_patch(draft, patch)
        synth = comb_synth.synthesize_combinational_block(
            base, outputs_spec=outputs, input_map=variables, inventory_limits=inventory,
            reclaim_dead_gates=args.get("reclaim_dead_gates", False))
        if not synth.get("ok"):
            return None, synth
        patch["add_components"].extend(synth["added_components"])
        patch["connect"].extend(synth["connect_nets"])
        if synth["remove_components"]:
            patch["remove_components"] = synth["remove_components"]
        reused = {item["comp_id"] for item in synth["reused_signals"]}
        for key in ("reclaimed_dead_gates", "reused_signals", "gate_count"):
            details[key] = synth[key]
    candidate, _ = apply_patch(draft, patch)
    ids = {item["id"] for item in patch["add_components"]} | reused
    details["self_verification"] = counter.verify(candidate, ids)
    return patch, details
