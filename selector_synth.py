"""Counter-addressed lookup tables with a residual binary control variable."""
import re


def task_table(text):
    """Recognize only unambiguous two-condition requests, never discard extra constraints."""
    if not isinstance(text, str) or len(text) > 600:
        return None
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"^请按「示例[一二三四五六七八九十\d]+：可控计数型序列信号发生器」的规范设计电路并完成仿真与出图[：:]", "", text)
    pattern = r"(?:请)?(?:使用|采用|用)(?:同步四位二进制计数器)?74HC161(?:与|和|及)(?:数据选择器|多路选择器)(?:搭建|设计|实现)(?:可控)?(?:计数型)?序列(?:信号)?发生器[：:]"
    if not re.match(pattern, text, re.I):
        return None
    parts = re.split("[；;，,。]", re.sub(pattern, "", text, flags=re.I).rstrip("。"))
    rows = {}
    control = ""
    for part in parts:
        m = re.fullmatch(r"(?:当)?(?:控制输入|控制信号)?([A-Za-z]\w{0,15})=([01])时(?:循环)?输出(?:序列)?([01]{4}|[01]{8})", part)
        if not m or (control and control != m[1]) or m[2] in rows:
            return None
        control, rows[m[2]] = m[1], m[3]
    if len(rows) != 2 or len(rows["0"]) != len(rows["1"]):
        return None
    return control, [rows["0"], rows["1"]]


def make_patch(rows, control, output, selector, horizon=0, reset=1):
    if selector not in ("74HC151", "74HC153"):
        raise ValueError("请选择 74HC151 或 74HC153")
    size = 8 if selector == "74HC151" else 4
    if (not isinstance(rows, list) or len(rows) != 2 or
            any(not isinstance(row, str) or len(row) != size or not re.fullmatch("[01]+", row) for row in rows)):
        raise ValueError(f"{selector} 需要两行各 {size} 位的二进制表，按地址递增排列")
    reserved = {"CLK", "VCC", "GND", "CTRL_INV", "ADDR0", "ADDR1", "ADDR2"}
    for name in (control, output):
        if not isinstance(name, str) or not re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,15}", name) or name.upper() in reserved:
            raise ValueError("控制名和输出名必须是独立信号名")
        reserved.add(name.upper())
    mux = "U2" if size == 8 else "U2A"
    comps = [dict(id="U1", chip="74HC161"), dict(id=mux, chip=selector, unit="A")]
    nets = {"CLK": ["CLK", "U1.CLK"], control: [control],
            "VCC": ["U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT"],
            "GND": [mux + ".E_N"] + [f"U1.D{i}" for i in range(4)], output: [mux + ".Y"]}
    for i in range(size.bit_length()-1):
        nets[f"ADDR{i}"] = [f"U1.Q{i}", f"{mux}.S{i}"]
    data = []
    for j, pair in enumerate(zip(*rows)):
        net = ("GND", control, "CTRL_INV", "VCC")[int("".join(pair), 2)]
        if net == "CTRL_INV" and net not in nets:
            comps.append(dict(id="U3A", chip="74HC04", unit="A"))
            nets[control].append("U3A.A")
            nets[net] = ["U3A.Y"]
        nets[net].append(f"{mux}.I{j}")
        data.append(net)
    if len(nets[control]) == 1:
        raise ValueError("两个工况相同，不需要控制端，请检查题意")
    # Keep each condition aligned to a complete address cycle, including historical horizons.
    block = max(16, ((horizon + size - 1) // size) * size)
    if block > 128 or not 0 <= reset <= 32:
        raise ValueError("历史验证窗口不适合自动合并，请分工况复验")
    patch = dict(title=f"74HC161 + {selector} 可控序列", description=f"地址低位在前，{control}=0/1 对应 {rows[0]} / {rows[1]}",
                 add_inputs=[dict(name="CLK", kind="clock"), dict(name=control, kind="signal")],
                 add_components=comps, add_outputs=[dict(name=output, net=output)],
                 connect=[dict(net=n, nodes=p) for n, p in nets.items()],
                 validate="sim", cycles=2*block, reset_cycles=reset, vector_layout="run_only",
                 vectors=[{control: v} for v in (0, 1) for _ in range(block)],
                 assertions=[dict(type="output_sequence", output=output, expected=row, when_inputs={control: v})
                             for v, row in enumerate(rows)])
    return patch, data
