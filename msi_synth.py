"""Strict three-variable SOP lowering. Unrecognized constraints stay with the agent."""
import itertools
import re


def parse_request(text):
    """Accept only complete design requests, never extract equations from free prose."""
    if not isinstance(text, str) or len(text) > 1500:
        return []
    text = re.sub(r"\s+", "", text).replace("′", "'").replace("’", "'")
    text = re.sub(r"^请按「(?:示例[一二三四五六七八九十\d]+：)?中规模组合功能器件应用」的规范设计电路并完成仿真与出图[：:]", "", text)
    boards = []
    for index, part in enumerate(re.split("[；;]", text.rstrip("。")), 1):
        part = part.removeprefix(f"{index}.")
        m = re.fullmatch(
            r"(?:请)?(?:采用|使用|用)(?:(?:3-8)?译码器74HC138|(?:双4选1)?数据选择器74HC153|74HC(?:138|153))"
            r"实现(双输出)?组合(?:逻辑)?函数[：:]?([A-Z0-9=',，+]+?)"
            r"([，,]以三路开关作为输入[、,，]发光二极管作为输出指示)?(?:并验证其?真值表)?", part)
        if not m:
            return []
        equations = []
        for pair in re.split("[，,]", m[2]):
            lhs, _, rhs = pair.partition("=")
            if not re.fullmatch("[A-Z][0-9]?", lhs) or not re.fullmatch(r"(?:[A-Z]'?){1,3}(?:\+(?:[A-Z]'?){1,3}){0,7}", rhs):
                return []
            equations.append((lhs, rhs))
        if len(equations) > 2 or (m[1] and len(equations) != 2):
            return []
        chip = "74HC138" if "74HC138" in part else "74HC153"
        board = compile_sop(chip, equations, bool(m[3]))
        if not board:
            return []
        boards.append(board)
    return boards if len(boards) <= 4 else []


def compile_sop(chip, equations, indicators=False):
    variables = sorted({v for _, expr in equations for v in expr if v.isalpha()})
    outputs = [name for name, _ in equations]
    if len(variables) != 3 or len(set(variables + outputs)) != 3 + len(outputs):
        return None
    a, b, c = variables
    nets = {v: [v] for v in variables + ["VCC", "GND"]}
    components, assertions, notes, columns = [], [], [], []
    rows = list(itertools.product((0, 1), repeat=3))

    def add(ref, kind, unit="A", value=""):
        components.append(dict(id=ref, chip=kind, unit=unit, value=value))

    def wire(name, *pins):
        nets.setdefault(name, []).extend(pins)

    if indicators:
        for i, var in enumerate(variables, 1):
            add(f"SW{i}", "SW")
            wire(var, f"SW{i}.OUT")
        notes.append("三路开关依次接 " + "、".join(variables) + "，每路输出串 470 Ω 电阻接 LED 阳极，阴极接地。")
    if chip == "74HC138":
        add("U1", chip)
        for var, pin in zip(variables, "CBA"):
            wire(var, "U1." + pin)
        wire("VCC", "U1.G1")
        wire("GND", "U1.G2A_N", "U1.G2B_N")
        notes.append(f"译码器 C、B、A 由高到低接 {a}、{b}、{c}，低有效输出经反相或与非门合并。")
    for i, (out, rhs) in enumerate(equations, 1):
        terms = [re.findall("[A-Z]'?", term) for term in rhs.split("+")]
        expr = " | ".join("(" + " & ".join("~" + v[0] if len(v) == 2 else v for v in term) + ")" for term in terms)
        assertions.append(dict(type="truth_table_expr", output=out, expr=expr))
        bits = [int(any(all(row[variables.index(v[0])] == (len(v) == 1) for v in term)
                        for term in terms)) for row in rows]
        columns.append(bits)
        if chip == "74HC138":
            selected = [j for j, bit in enumerate(bits) if bit]
            if not 1 <= len(selected) <= 4:
                return None
            gate = f"U{i+1}A"
            add(gate, ("74HC04", "74HC00", "74HC20", "74HC20")[len(selected)-1])
            for j, pin in zip(selected, "ABCD"):
                net = f"M_{j}"
                if net not in nets:
                    wire(net, f"U1.Y{j}_N")
                wire(net, f"{gate}.{pin}")
            if len(selected) == 3:
                wire("VCC", gate + ".D")
            wire(out, gate + ".Y")
            notes.append(f"{out} = Σm({', '.join(map(str, selected))})。")
        else:
            unit = "AB"[i-1]
            ref = "U1" + unit
            add(ref, chip, unit)
            if i == 1:
                wire(a, ref + ".S1")
                wire(b, ref + ".S0")
            wire("GND", ref + ".E_N")
            wire(out, ref + ".Y")
            data = []
            for j in range(4):
                net = ("GND", c, f"NOT_{c}", "VCC")[2*bits[2*j] + bits[2*j+1]]
                if net not in nets:
                    add("U2A", "74HC04")
                    wire(c, "U2A.A")
                    wire(net, "U2A.Y")
                wire(net, f"{ref}.I{j}")
                data.append(net)
            notes.append(f"{out} 用 {ref}，S1、S0 接 {a}、{b}，I0 至 I3 依次接 {'、'.join(data)}。")
        if indicators:
            add(f"R{i}", "RES", value="470Ω")
            add(f"LED{i}", "LED")
            wire(out, f"R{i}.P1")
            wire(f"LIGHT_{i}", f"R{i}.P2", f"LED{i}.A")
            wire("GND", f"LED{i}.K")
    title = chip + " " + "、".join(outputs)
    table = [variables + outputs, ["---"] * (3 + len(outputs))]
    table.extend([*row, *(col[k] for col in columns)] for k, row in enumerate(rows))
    summary = "".join(notes) + "\n\n" + "\n".join("| " + " | ".join(map(str, row)) + " |" for row in table)
    netlist = dict(title=title, description="".join(notes), components=components,
                   inputs=[dict(name=v, kind="signal", default=0) for v in variables],
                   outputs=[dict(name=v, net=v) for v in outputs],
                   nets=[dict(name=n, nodes=p) for n, p in nets.items()])
    return netlist, assertions, summary
