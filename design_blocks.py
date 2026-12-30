"""Small TTL building blocks and independent input/output contracts."""
import json
from functools import lru_cache
import itertools
import re

import simulator


class Board:
    def __init__(self, title, inputs, outputs):
        self.title = title
        self.parts = []
        self.inputs = inputs
        self.outputs = outputs
        self.wires = {n: [n] for n in [*inputs, "VCC", "GND"]}

    def add(self, ref, chip, **pins):
        unit = ref[-1] if ref[-1].isalpha() else "A"
        self.parts.append(dict(id=ref, chip=chip, unit=unit))
        for pin, net in pins.items():
            self.wires.setdefault(net, []).append(ref + "." + pin)

    def net(self):
        return dict(title=self.title, components=self.parts,
                    inputs=[dict(name=n, kind={"CLK": "clock", "RST_N": "reset_n"}.get(n, "signal"),
                                 default=int(n == "RST_N")) for n in self.inputs],
                    outputs=[dict(name=n, net=n) for n in self.outputs],
                    nets=[dict(name=n, nodes=p) for n, p in self.wires.items()])


def adder():
    b = Board("一位全加器", ["A", "B", "Cin"], ["SUM", "Cout"])
    b.add("U1A", "74HC86", A="A", B="B", Y="P")
    b.add("U1B", "74HC86", A="P", B="Cin", Y="SUM")
    b.add("U2A", "74HC00", A="A", B="B", Y="GN")
    b.add("U2B", "74HC00", A="P", B="Cin", Y="PN")
    b.add("U2C", "74HC00", A="GN", B="PN", Y="Cout")
    rows = [dict(**{"in": dict(zip(b.inputs, bits))},
                 out=dict(SUM=sum(bits) % 2, Cout=sum(bits) // 2))
            for bits in itertools.product(range(2), repeat=3)]
    table = ["|A|B|Cin|SUM|Cout|", "|---|---|---|---|---|"]
    table.extend("|" + "|".join(map(str, [*r["in"].values(), *r["out"].values()])) + "|" for r in rows)
    return b.net(), dict(assertions=[dict(type="truth_table_rows", rows=rows)]), (
        "令 P = A ⊕ B，SUM = P ⊕ Cin，Cout = AB + P·Cin。最后一级与非门直接输出进位。\n\n" + "\n".join(table))


def selectors():
    b = Board("三态数据选择器", ["D0", "D1", "D2", "D3", "S0", "S1"], ["M2", "M4"])
    for j in range(2):
        b.add("U1" + "AB"[j], "74HC04", A=f"S{j}", Y=f"N{j}")
        b.add("U2" + "AB"[j], "74HC125", A=f"D{j}", OE_N=("S0", "N0")[j], Y="M2")
    terms = []
    for i, unit in enumerate("ABCD"):
        a, c = [(("" if i & (1 << j) else "~") + f"S{j}") for j in range(2)]
        b.add("U3" + unit, "74HC00", A=a.replace("~S", "N"), B=c.replace("~S", "N"), Y=f"EN{i}")
        b.add("U1" + "CDEF"[i], "74HC04", A=f"EN{i}", Y=f"E{i}")
        b.add("U4" + unit, "74HC126", A=f"D{i}", OE=f"E{i}", Y="M4")
        terms.append(f"({a} & {c} & D{i})")
    return b.net(), dict(assertions=[
        dict(type="truth_table_expr", output="M2", expr="(~S0 & D0) | (S0 & D1)"),
        dict(type="truth_table_expr", output="M4", expr=" | ".join(terms))]), (
        "两路共用 D0、D1 和 S0。74HC125 低有效，M2 由 S0 选择。74HC126 高有效，"
        "S1 为高位，S1 S0 = 00、01、10、11 依次选 D0、D1、D2、D3。"
        "64 种稳态输入下两条总线各有且仅有一路使能。静态 ERC 的三态提醒保留，仿真未覆盖实物切换毛刺。")


def timer():
    b = Board("12 小时计时器 HH:MM", ["CLK", "RST_N"], ["HOUR_CARRY"])
    for i, prefix in enumerate(("M", "T", "H", "K"), 1):
        bits = [f"{prefix}{j}" for j in range(4)]
        pins = {f"D{j}": "GND" for j in range(4)}
        pins.update({f"Q{j}": bit for j, bit in enumerate(bits)})
        if i <= 2:
            # Asynchronous reload on 10 or 6. Enable tens on the preceding 9.
            b.add("U6" + "AC"[i-1], "74HC00",
                  A=bits[1], B=bits[3 if i == 1 else 2], Y=prefix+"VALID")
            b.add("U6" + "BD"[i-1], "74HC00", A=prefix+"VALID", B="RST_N", Y=prefix+"LD")
            b.add("U5" + "AB"[i-1], "74HC04", A=prefix+"LD", Y=prefix+"LDN")
            b.add(f"U{i}", "74HC191", CLK="CLK", D_U="GND", CTEN_N="GND" if i == 1 else "N9",
                  LOAD_N=prefix+"LDN", **pins)
        else:
            b.add(f"U{i}", "74HC161", CLK="CLK", CLR_N="RST_N",
                  ENP="HOUR_CARRY" if i == 3 else "INC_K", ENT="VCC",
                  LD_N="KEEP_H" if i == 3 else "NOT_11", **pins)
        seg = {p: prefix+"_"+p for p in "abcdefg"}
        b.add(f"U{i+10}", "74HC48", LT_N="VCC", RBI_N="VCC", **dict(zip("ABCD", bits)), **seg)
        b.add(f"D{5-i}", "SEG7_CC", COM="GND", dp="GND", **seg)
    b.add("U7A", "74HC00", A="M3", B="M0", Y="N9")
    b.add("U8A", "74HC20", A="M3", B="M0", C="T2", D="T0", Y="N59")
    b.add("U5C", "74HC04", A="N59", Y="HOUR_CARRY")
    b.add("U8B", "74HC20", A="HOUR_CARRY", B="H3", C="H0", D="VCC", Y="NOT_09")
    b.add("U9A", "74HC20", A="HOUR_CARRY", B="K0", C="H0", D="VCC", Y="NOT_11")
    b.add("U7B", "74HC00", A="NOT_09", B="NOT_09", Y="INC_K")
    b.add("U7C", "74HC00", A="NOT_09", B="NOT_11", Y="ZERO_H")
    b.add("U7D", "74HC00", A="ZERO_H", B="ZERO_H", Y="KEEP_H")
    b.parts.sort(key=lambda c: (c["chip"] == "SEG7_CC", c["id"]))
    check = dict(type="display_sequence", counter_spec=dict(fields=[
        dict(min=0, max=11, width=2), dict(min=0, max=59, width=2)]))
    return b.net(), dict(mode="seq", cycles=725, reset_cycles=1, assertions=[check]), (
        "每拍代表一分钟。两片 74HC191 分别模 10、模 6，分钟到 59 时才允许小时计数。"
        "两片 74HC161 在 09:59 进位、11:59 同步归零。D1 至 D4 依次为时十、时个、分十、分个。"
        "复位后逐拍核对 720 个时刻和回零。实物需检查异步装载脉宽，数码管各段按器件规格限流。")


_PATTERNS = {
    "adder": r"(?:用|使用|采用)74HC00[与和、]74HC86(?:设计|搭建|实现)一位(?:二进制)?全加器(?:，通过仿真给出完整真值表并验证进位与和输出)?",
    "selectors": r"(?:利用|用|使用)三态缓冲器74HC125[、和与]74HC126分别(?:搭建|设计|实现)2选1数据选择器与4选1数据选择器(?:，验证选通控制与三态隔离功能)?",
    "timer": r"(?:用|使用|采用)74HC191等芯片设计12小时数字计时器，用七段数码管显示小时与分钟（范围00:00[–—~-]11:59(?:，周期示意即可)?）",
    "divider": r"(?:用|使用|采用)74HC161设计(\d{1,2}(?:\.5)?)分频电路",
}
LABELS = {"adder": "全加器和与进位（8 行）", "selectors": "双总线选通与三态互斥（S1 高位）",
          "timer": "00:00 至 11:59 逐分钟显示并回零（至少 721 拍）"}


def identify(text):
    body = re.sub(r"\s+", "", text).strip("。；;")
    body = re.sub(r"^[1-9]\.", "", body)
    for kind, pattern in _PATTERNS.items():
        match = re.fullmatch(pattern, body)
        if match:
            return kind, float(match[1]) if kind == "divider" else None
    return "", None


def plans(text):
    body = re.sub(r"^请按「(?:示例[一二三四五六七八九十\d]+：)?(?:组合逻辑电路与三态数据选择|中规模计数器综合应用（计时与分数分频）)」的规范设计电路并完成仿真与出图[：:]", "", text.strip())
    result = []
    for part in re.split("[；;。]", body.rstrip("。")):
        kind, value = identify(part)
        if kind == "divider" and 1.5 <= value <= 16:
            result.append((None, dict(kind="frequency_divider", divisor=value, output="DIV"),
                           f"使用 74HC161 分频，按半周期核对 DIV 的 {value:g} 分频波形。"))
        elif kind in LABELS:
            result.append({"adder": adder, "selectors": selectors, "timer": timer}[kind]())
        else:
            return []
    return result if len(result) <= 4 else []


def verify(kind, draft):
    # Cache only the outcome, tied to all wiring and port ordering, never a user-supplied trace.
    try:
        return _check(kind, json.dumps(draft, sort_keys=True))
    except (KeyError, TypeError, ValueError, IndexError):
        return "端口或接线不完整，无法执行独立核验"


@lru_cache(maxsize=12)
def _check(kind, encoded):
    net = json.loads(encoded)
    if kind == "timer":
        sim = simulator.simulate_netlist(net, mode="seq", cycles=725, reset_cycles=1)
        seq = (sim.get("observables") or {}).get("display_sequence") or []
        for tick in range(721):
            target = f"{tick // 60 % 12:02}{tick % 60:02}"
            actual = seq[tick] if tick < len(seq) else "缺失"
            if actual != target:
                return f"第 {tick} 拍应显示 {target}，实测 {actual}。检查分钟 59 进位和 11:59 回零。"
        return "" if sim.get("converged") else "仿真未收敛"
    if len(net["inputs"]) != (3 if kind == "adder" else 6):
        return "全加器需 A、B、Cin，双选择器共用 D0、D1、S0，另接 D2、D3、S1"
    probes = {}
    if kind == "selectors":
        pin_net = {p: n["name"] for n in net["nets"] for p in n["nodes"]}
        buses = {o["name"]: o["net"] for o in net["outputs"]}
        for size, chip, pin in [(2, "74HC125", "OE_N"), (4, "74HC126", "OE")]:
            ids = [c["id"] for c in net["components"] if c["chip"] == chip
                   and pin_net.get(c["id"]+".Y") == buses[f"M{size}"]]
            if len(ids) != size:
                return f"M{size} 应由 {size} 路 {chip} 驱动"
            probes[size] = []
            for ref in ids:
                name = "PROBE_" + ref
                probes[size].append(name)
                net["outputs"].append(dict(name=name, net=pin_net[ref+"."+pin]))
    rows = simulator.simulate_netlist(net, mode="comb").get("truth_table") or []
    if len(rows) != 2 ** len(net["inputs"]):
        return "完整真值表未覆盖"
    for row in rows:
        x, y = row["inputs"], row["outputs"]
        if kind == "adder":
            total = x["A"] + x["B"] + x.get("Cin", x.get("Ci"))
            if (y.get("SUM", y.get("S")), y.get("Cout", y.get("Co"))) != (total % 2, total // 2):
                return f"和或进位错误，反例 {x}"
        else:
            for size, enabled in ((2, 0), (4, 1)):
                levels = [y[p] for p in probes[size]]
                if any(v not in (0, 1) for v in levels) or levels.count(enabled) != 1:
                    return f"M{size} 并非恰好一路使能，反例 {x}"
                index = x["S0"] + (2*x["S1"] if size == 4 else 0)
                if y[f"M{size}"] != x[f"D{index}"]:
                    return f"M{size} 应选 D{index}（S1 高位），反例 {x}"
    return ""
