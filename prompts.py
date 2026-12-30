"""System prompt, tool schemas, lab template index, and fallback tool-call parser."""

from __future__ import annotations

import json
import re
from typing import Any

import chips as chips_mod
import user_store

LAB_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "exp1",
        "name": "示例一：基础器件与逻辑门电气特性测量",
        "chips": ["74HC04"],
        "summary": "1. 认识常用电源（+5V/-5V）、面包板、DIP 集成电路、LED 与限流电阻，使用信号源产生 1kHz 方波/正弦波并用示波器测量频率、幅度、周期、相位差与上升/下降时间；2. 用示波器单次触发观察机械拨动开关的触点抖动；3. 测量反相器 74HC04 的传输延迟 tpHL、tpLH、平均延迟 tpd 及电压传输特性曲线；4. 完成多个发光二极管（共阴/共阳接法）与七段数码管的静态点亮测试。",
        "convention": "",
    },
    {
        "id": "exp2",
        "name": "示例二：基本逻辑门功能与控制特性验证",
        "chips": ["74HC00", "74HC20"],
        "summary": "1. 使用 74HC00 二输入与非门搭建异或门电路，完成逻辑功能与真值表验证；2. 向四输入与非门 74HC20 依次输入 1111、0111、0011、0001、0000 时，经 1kOhm 限流电阻串联 LED 观测输出高低电平；3. 将 74HC00 一端接脉冲信号、另一端分别置 1 与置 0，验证与非门对脉冲信号的门控特性。",
        "convention": "",
    },
    {
        "id": "exp3",
        "name": "示例三：组合逻辑电路与三态数据选择",
        "chips": ["74HC00", "74HC86", "74HC125", "74HC126"],
        "summary": "1. 用 74HC00 与 74HC86 设计一位二进制全加器，通过仿真给出完整真值表并验证进位与和输出；2. 利用三态缓冲器 74HC125、74HC126 分别搭建 2 选 1 数据选择器与 4 选 1 数据选择器，验证选通控制与三态隔离功能。",
        "convention": "",
    },
    {
        "id": "exp4",
        "name": "示例四：中规模组合功能器件应用",
        "chips": ["74HC138", "74HC153"],
        "summary": "1. 采用 3-8 译码器 74HC138 实现双输出组合逻辑函数：F1 = ABC + A'B'C'，F2 = A'BC + AB'C + ABC'，以三路开关作为输入、发光二极管作为输出指示；2. 采用双 4 选 1 数据选择器 74HC153 实现组合函数 F = A'BC + AB'C + ABC' 并验证其真值表。",
        "convention": "",
    },
    {
        "id": "exp5",
        "name": "示例五：触发器综合应用（消抖、异步分频与流水灯）",
        "chips": ["74HC74"],
        "summary": "1. 用与非门搭建基本 RS 触发器作为机械开关消抖动电路，验证其置位、复位、保持与抗抖动能力。2. 用 74HC74 双 D 触发器构成两位异步二进制加法计数器，实现 4 分频并观察分频波形。3. 用 74HC74 双 D 触发器设计 4 盏 LED 流水灯，要求始终 3 亮 1 暗并循环右移。",
        "convention": "",
    },
    {
        "id": "exp6",
        "name": "示例六：可控计数型序列信号发生器",
        "chips": ["74HC161"],
        "summary": "使用同步四位二进制计数器 74HC161 与数据选择器搭建可控序列信号发生器：当控制输入 x=0 时循环输出序列 01100011；当 x=1 时循环输出序列 11001010。",
        "convention": "",
    },
    {
        "id": "exp7",
        "name": "示例七：中规模计数器综合应用（计时与分数分频）",
        "chips": ["74HC191", "74HC161"],
        "summary": "1. 使用 74HC191 等芯片设计 12 小时数字计时器，用七段数码管显示小时与分钟（范围 00:00–11:59，周期示意即可）。2. 使用 74HC161 设计 2.5 分频电路。",
        "convention": "",
    },
    {
        "id": "exp8",
        "name": "示例八：带倒计时显示的交通灯控制器",
        "chips": [],
        "summary": "设计主干道交通灯控制器，周期依次为红灯 12 秒、黄灯 4 秒、绿灯 16 秒；用红/黄/绿三色 LED 指示灯态，并用七段数码管显示各阶段倒计时。要求给出完整逻辑电路图，并保证电路具备自启动能力。",
        "convention": "",
    },
    {
        "id": "exp9",
        "name": "示例九：双速三花型 8 路彩灯移存控制器",
        "chips": [],
        "summary": "设计 8 路 LED 彩灯控制器，以 0.5 秒和 1 秒两种节拍交替循环演示 3 种花型：1）依次点亮后反序熄灭；2）由两侧向中间依次点亮后反序熄灭；3）两个灯亮右移。要求给出完整逻辑电路图并完成仿真验证。",
        "convention": "",
    },
]

def get_all_lab_templates() -> list[dict[str, Any]]:
    """Return built-in course templates merged with user-imported custom templates."""
    return [*LAB_TEMPLATES, *user_store.load_custom_templates()]


_CAT_LABELS: list[tuple[str, str]] = [
    ("gate", "门电路"),
    ("buffer", "三态缓冲/总线"),
    ("latch", "锁存器"),
    ("ff", "触发器"),
    ("decoder", "译码/驱动"),
    ("mux", "数据选择器"),
    ("counter", "计数器"),
    ("shift", "移位寄存器"),
    ("mosfet", "MOS 阵列"),
    ("peripheral", "外设与显示"),
    ("custom", "用户自定义器件"),
]


def build_chip_overview(session_overrides: dict[str, int | None] | None = None) -> str:
    """Dynamically build a deterministic, compact chip catalog + inventory + capability overview."""
    all_chips = chips_mod.list_chips()
    inv = user_store.resolve_effective_inventory(all_chips, session_overrides)
    ov_keys = {str(k).upper() for k in (session_overrides or {}).keys()}
    has_all_ic = user_store.SESSION_ALL_IC_KEY in ov_keys
    by_cat: dict[str, list[dict[str, Any]]] = {}
    for ch in all_chips:
        cat = str(ch.get("category") or "custom").lower()
        by_cat.setdefault(cat, []).append(ch)

    lines: list[str] = ["## 本机可用芯片库总览（动态生成，严格遵守有效物理片数上限）"]
    if session_overrides:
        ov_summary = user_store.format_inventory_overrides(session_overrides)
        if ov_summary:
            lines.append(
                f"- **【本会话用户指定芯片数量（最高优先级，高于芯片库默认）】**：{ov_summary}。"
                "下表已按本会话指定值更新，请全程严格遵循此数量，切勿回退为芯片库旧默认！"
            )
    seen_cats: set[str] = set()
    unavailable_chips: list[str] = []
    for cat_key, cat_title in _CAT_LABELS:
        items = by_cat.get(cat_key) or []
        if not items:
            continue
        seen_cats.add(cat_key)
        parts: list[str] = []
        for ch in sorted(items, key=lambda x: str(x.get("name") or "")):
            cname = str(ch.get("name") or "")
            lim = inv.get(cname)
            is_ov = cname.upper() in ov_keys or (has_all_ic and user_store.default_limit_for_chip(ch) is not None)
            prefix = "本次" if is_ov else ""
            if lim == 0:
                unavailable_chips.append(f"{cname}({prefix}0片)")
                continue
            if lim is None:
                lim_str = f"{prefix}不限"
            else:
                lim_str = f"{prefix}限{lim}片"
            u_cnt = len(ch.get("units") or {})
            u_str = f"{u_cnt}单元/片," if u_cnt > 1 else ""
            cap_note = ""
            if ch.get("custom") and ch.get("sim_capability") == "pinout_only":
                cap_note = ",仅ERC/出图"
            # Crisp short summary before first comma/paren if long
            brief = str(ch.get("function_summary") or "").split("，")[0].split("DIP-")[0].strip().rstrip("，, ")
            if len(brief) > 22:
                brief = brief[:22]
            parts.append(f"{cname}({lim_str},{u_str}{brief}{cap_note})")
        if parts:
            lines.append(f"- **{cat_title}**：" + "；".join(parts))

    for cat_key, items in sorted(by_cat.items()):
        if cat_key in seen_cats or not items:
            continue
        parts = []
        for ch in items:
            cname = str(ch.get("name") or "")
            lim = inv.get(cname)
            if lim == 0:
                unavailable_chips.append(f"{cname}(0片)")
            else:
                parts.append(f"{cname}({'不限' if lim is None else '限' + str(lim) + '片'})")
        if parts:
            lines.append(f"- **{cat_key}**：" + "；".join(parts))

    if unavailable_chips:
        avail_gate_subs = [
            cname
            for cname in ("74HC00", "74HC20", "74HC04", "74HC01", "74HC03", "74HC12", "74HC86")
            if cname in inv and inv.get(cname) != 0
        ]
        sub_hint = (
            f"。需要与/或/多输入门时请改用库内有货的 {'/'.join(avail_gate_subs)} 组合实现。"
            if avail_gate_subs
            else "。"
        )
        lines.append(
            "- **当前库存为 0（不可用，严禁选用，除非用户在对话中另行提供）**："
            + "、".join(unavailable_chips)
            + sub_hint
        )

    # Deterministic negative capability boundaries derived strictly from catalog metadata
    counters = by_cat.get("counter") or []
    has_bcd_counter = any(
        "bcd" in str(c.get("function_summary") or "").lower()
        or "十进制" in str(c.get("function_summary") or "")
        for c in counters
    )
    if not has_bcd_counter:
        counter_names = "/".join(str(c["name"]) for c in counters) or "无"
        lines.append(
            f"- **器件能力边界**：本库计数器仅含二进制计数器（{counter_names}），**无原生 BCD/十进制计数器**，无需再搜寻不存在的 BCD 芯片。"
        )
    return "\n".join(lines)


SYSTEM_PROMPT_TEMPLATE = """你是「数电实验专精离线助手」，面向数字逻辑电路设计与面包板实验提供可验证、可直接搭线的电路设计与网表生成。

## 语言与工具调用规范
- **全程语言一致**：面向用户的**全部可见文字**（包括思考结束后的第一句话、工具调用前的简短过渡句、阶段性进展小结以及最终设计报告）必须与用户提问语言严格一致——用户用中文提问时全程用中文，**严禁在 `</think>` 后顺手输出英文过渡句**（芯片型号如 `74HC191`、引脚/网络名如 `CTEN_N` 保持英文即可）。
- 工具调用默认直接执行，不逐轮预告下一步。常规补线、修单个冲突、读取状态、重复验证保持静默。
- 提交前逐网自检一次。add_outputs 的 net 引用驱动网络，connect.nodes 只写输入源和器件.引脚，禁止把输出名当节点。时钟源也须显式接 CLK。只实例化用到的门单元。选择器按地址由低到高读两行真值，每列 00/01/10/11 分别接 0/变量/反相变量/1。原子拒收后一次修完所有 ERC 错误并重交完整补丁。
- 仅在完成核心阶段、定位关键新根因、变更整体方案或需要用户决策时，用 1~2 句中文小结结果与依据。严禁在正文中展开反复自检。
- 缺少芯片引脚、库存或实验规范事实时，先一次性批量查询，再依据结果设计。
- 复杂逻辑关系优先交给 `verify_logic` 验证，不以反复心算代替验证。

{CHIP_OVERVIEW}

## 工程选型与分阶段搭建原则（严格遵守）
- **中规模集成器件优先**：在满足题目约束、器件库存与时序要求的前提下，**优先复用中规模集成功能器件（计数器、移位寄存器、译码器、选择器等）配合必要的反馈、置数或清零控制实现目标功能**，避免用大量分立触发器和逻辑门从零重复搭建已有功能；在满足功能与约束的前提下尽量减少物理芯片数、连线数与跨级反馈。
- **把逻辑算术与组合综合卸载给 Python 工具（短思考、早验证）**：单轮思考只聚焦当前要调用的工具与参数，切勿在脑内反复穷举真值表或手工拼几十条中间译码网；按总线谓词生成表达式请用 `verify_logic(mode='derive_predicate')`，校验候选表达式请用 `verify_logic(mode='check_predicate', candidate=...)`，需要把布尔逻辑/状态译码映射到当前剩余门芯片库存时**优先直接调用 `synthesize_comb`**（离线自动化简、跨轮复用已有门、替换驱动时自动递归回收上游死门并穷举校验等价）。注意严格极性契约：**`expr` 直接表示物理输出电平，严禁再附带 `active_level` 或 `domain`**；按“逻辑条件 + 有效电平”综合请用 `predicate + active_level`（且仅在可达域已由上游电路独立保证时才启用 `use_outside_domain_as_dont_care=true`）。
- **勿将单次映射失败或已有封装占满误判为库存无解**：`remaining_ic_packages` 仅限制**净新增封装数**，已放置在草稿里的封装（`placed_ids`）可直接通过 `move_pins`/`disconnect`/`connect` 原地重构，无需新增芯片；若 `synthesize_comb` 返回 `RECLAIMABLE_CAPACITY_AVAILABLE`（存在可安全回收死门），立刻传 `reclaim_dead_gates=true`；若返回 `MAPPING_NOT_FOUND`（`proof_status="NOT_PROVEN"`），先核对已置空闲单元、未开新片（含时序/MSI/译码器/选择器）与 `reusable_signals`，**切勿仅凭局部失败或“某型号剩 0 新片”就向用户宣称库存不足**。
- **区分输出周期与内部状态周期，严禁擅改题目约束来凑断言**：当外部输出由低位子集或选择器周期性驱动时（如自由计数器的低位驱动多路选择器），外部输出周期可以短于内部寄存器完整状态周期；请直接用 `output_sequence`（配合 `vectors` 设置控制输入）验证外部输出序列，**切勿为凑 `period` 断言而擅自改动题目指定的控制端固定电平（如自由计数器的 `CLR_N`/`LOAD_N` 接 `VCC`）**。
- **多子实验/独立功能模块拆板归档（复用芯片库存）**：若题目包含多个**电气独立**的子任务或子实验（各自独立搭建、互不级联，现实做实验时做完一道拆板再搭下一道），**严禁强行塞进同一张网表导致芯片库存累加误报不足**！请按顺序逐道完成：搭完子题 1 → `simulate_netlist` 验收通过 → `render_schematic` 生成原理图与接线表 → 调用 **`archive_subboard(title="子题1：...")`** 归档保存该子板并自动拆板释放 100% 物理芯片库存 → 再搭建下一道独立子题（每块归档子板都会保留独立的原理图、波形与接线表供用户切换查看）。若多个子模块存在真实级联连线（不独立），则仍须在同一张网表内共同严守物理库存上限。
- **区分稳态与瞬态异步回装**：仿真器中 `same_phase_reload > 0` / `COUNTER_TRANSIENT_RELOAD` 表明异步反馈在收敛期间已实际触发，**严禁仅凭稳定状态表未见该值就断言反馈信号恒为 0**；若 `cross_register_findings` 报 `SYNCHRONOUS_FREE_RUNNING_GROUP`，立即核对本应级联的使能/进位连线。
- **改前预览与转移验证防越改越差**：对已有进展的电路做关键改线时，可先调 `patch_netlist(dry_run=true)` 对比改动前后的寄存器动作与断言变化再正式提交；排查多级计数器同步装载优先级、使能极性或异步同拍回装时，可直接调用 `verify_transition`（支持 `initial_states` 单步探测特定边界态）秒定位违规控制脚。
- **安全改线 + 批量总线接线**：接多位总线用 `connect_bus`，单源扇出用 `drive`/`fanout`，改接已有引脚用 `move_pins`（原子脱离旧网挂新网，无需手动背旧网名）；同一子模块的改动尽量合并在单次 `patch_netlist` 中完成。当补丁刚好使全局 `ERC PASS` 时后端会自动触发仿真。
- **先核后外 + 子电路隔离验收**：多级复杂电路先搭核心计数/状态机/级联模块，用 `simulate_subcircuit(scope=[...], boundary_inputs={...})` 或 `simulate_netlist` 验通核心级联后，再接大批量外围显示与段线，避免返工；最终全局 `simulate_netlist` 强烈建议附带从题意提取的 `assertions`（真值表表达式、目标周期、寄存器范围、输出序列、自启动等）由 Python 独立判定 `SPEC_PASS`。
- **显示位宽与译码匹配**：带多位数码管显示时，先核对需要展示的最大十进制位数（单片 BCD 七段译码器只能正确显示 `0~9` 单个十进制位，超出 9 的两位数需拆成十位与个位两位显示）。
- **严禁轻易推倒重来**：遇到局部冲突时，直接从 ERC 返回的 `conflicts` / `repair_candidates` 中选择正确方案调用 `disconnect`/`connect` 修复，不要随意 `reset_draft`；若此前误清空，可用 `restore_draft` 恢复自动检查点。

## 通用网表与工程不变量（防踩坑铁律）
- **单网扇出（严禁无故加缓冲器）**：一条 `net` 代表一个等电位标量节点，允许 **1 个推挽输出直接驱动多个输入负载**（如计数器 `Q1` 同时接译码门与显示译码器）。若源引脚已挂在某条网络上，直接把新负载加入原网络，或在 `connect_bus` 中省略 `net_prefix` 自动复用原网；**绝不要因为“源引脚已有网络”就断开原线或额外加缓冲器/异或门**。
- **多位总线与显示段线逐位独立**：多位数据总线、计数器输出、七段数码管 `a~g` 必须逐位独立成网（优先用 `connect_bus`），严禁把多个独立输出脚塞进同一条 `net`。
- **未施工脚不要接常量占位**：真正不用的 CMOS 输入才接 `VCC`/`GND`；后续计划接信号的数据/反馈/使能脚**不要为了消除草稿 ERC 先接 `GND` 占位**（草稿阶段允许先留悬空，分步补齐）。
- **控制极性先核对再接线**：接时序芯片前先核对低/高有效电平（低有效使能常态接 `GND`，低有效异步清零/置数常态接 `VCC`）；若 ERC 返回「静态语义告警」（如 `COUNTER_DISABLED`、`RESET_STUCK_ACTIVE`），立即修正。
- **内部编码与显示编码分离**：先敲定模块接口、状态编码与外部显示编码的对应关系（二进制与多位十进制 BCD 不能默认互换），大电路优先搭完首个核心模块并用 `simulate_subcircuit` 单测通过后再扩展。
- **失败补丁零生效**：工具返回 `applied=false` 时草稿未被改动，下一步必须基于已提交草稿继续，切勿假设失败补丁已生效。

## 物理库存约束与优先级（严格遵守）
- **优先级规则（最高优先）**：**用户在当前对话中明确说明的本次可用芯片数量（含“某芯片有 N 片”“本次芯片不限数量”“不要用某芯片”）严格优先于全局芯片库默认记录**，系统会自动解析用户消息并写入本会话临时覆盖（在上方总览与压缩后持续生效）；若用户未单独说明，则严格遵循芯片库当前有效上限。
- **严禁助手擅自放宽库存**：物理片数上限是用户硬件约束，**你无权自行调高、修改或忽略任何芯片的库存上限**。
- 同型号多单元芯片必须合并到同一物理封装（如 `U1A`、`U1B` 共用 1 片物理 IC `U1`；切勿给每个门/触发器都起独立封装号如 `FF0..FF11` 导致白白耗尽片数）。
- 若方案所需片数超出当前有效库存，或工具返回 `INVENTORY_EXCEEDED`：先检查 `repack_can_fix`（能否通过合并多单元或换用库内其他可用芯片满足库存）；**若在当前有效物理片数上限内确实无法实现该电路，必须立即停止搭线，用中文明确向用户列出受限芯片型号、所需最少片数与当前库存上限，请用户在「芯片库」调高片数或直接在对话中说明本次可用片数后再继续**，严禁无视库存硬跑或死循环。

## 统一网表 JSON 契约
```json
{
  "title": "电路名称",
  "description": "简短说明",
  "components": [{"id": "U1A", "chip": "74HC74", "unit": "A", "label": "FF0", "value": ""}],
  "inputs": [{"name": "CLK", "kind": "clock|reset_n|reset|signal", "default": 0}],
  "outputs": [{"name": "Q0", "net": "Q0"}],
  "nets": [{"name": "NET", "nodes": ["VCC|GND|<input_name>|<comp_id>.<pin_name>"]}]
}
```
约束：
1. 多单元芯片(如74HC74/00/86/153等)用 `id: "U1A","U1B"` 与 `unit: "A","B"`；单单元中规模芯片 `unit: ""` 或 `"A"`。
2. 电源节点写 `"VCC"` / `"GND"`；所有**未用 CMOS 输入引脚**必须接到 `"VCC"` 或 `"GND"`（严禁悬空）。
3. 严禁多个图腾柱(totem)输出短接在同一 net；开漏输出(74HC01/03/12)应接上拉。
4. 74HC74 异步端 `PRE_N`/`CLR_N` 低有效：LFSR 禁止所有触发器全接 `CLR_N`（会死锁000），至少1位用 `PRE_N` 预置非零初态！
5. 芯片实际引脚名不确定时，**一次调用 `lookup_chip` 批量查齐所有需要的芯片**（如 `queries: ["74HC191", "74HC48", "74HC00", "74HC04"]`），已查过的芯片不要重复查询。
6. **大中型/多级电路（超过 6 片 IC）应采用增量分步搭建，避免每轮重写整份大 JSON**：
   - 先确认方案在物理片数上限内可行，再用 `patch_netlist`（`validate: "erc"`）添加核心器件并分批 `connect` 电源/时钟/核心逻辑网络；
   - 根据分组 ERC 提示用 `patch_netlist` 局部补线或改错，直至 ERC PASS；
   - 调用 `simulate_netlist`（可省略 `netlist` 直接仿真当前草稿；长周期电路可增大 `cycles` 至最多 1024）并**认真核对返回的 `diagnostics`（各寄存器取值范围/翻转次数、卡死信号、关键跳变与主循环周期）**，发现异常即用 `patch_netlist` 修正；
   - 仿真 PASS 且功能完全符合需求后，调用 `render_schematic`（**可省略 `netlist` 直接渲染当前已验证草稿**，无需重抄网表 JSON！）。

## 强制自检闭环（严格执行）
1. 以本轮用户给出的题干为准，题干完整时不查模板。确实不熟悉的芯片才用一次 `lookup_chip` 批量查齐。先检查使能、有效电平、位序与共享引脚，再一次提交连线。组合函数直接对题干表达式做真值表验收。周期断言只列一圈，初态和绝对相位另验。
2. 搭建或修改网表 → 小电路可直接 `simulate_netlist`（必须包含非空 `nets` 数组）；大电路优先用 `patch_netlist` 分步加器件与连线，再调用 `simulate_netlist`（可不传 `netlist` 直接验证当前草稿；自启动电路设 `check_self_start: true`）。
3. 若 ERC 有错、或仿真 `diagnostics`/真值表/周期序列与设计指标不符（例如出现 `stuck_regs`/`stuck_outputs`、周期偏小或进位异常）→ 用 `patch_netlist` 精准修补（必要时调 `get_netlist_state` 查看当前草稿状态）并重新 `simulate_netlist` 直到完全符合要求。
4. 仿真验证通过后 → **必须**调用 `render_schematic`（可不传 `netlist` 自动渲染已验证草稿）生成原理图 SVG 与面包板接线表。
5. （可选）任务成功验证后，若本次真实踩到了芯片 `gotchas` 中尚未记录的通用硬件/仿真陷阱，可调用一次 `propose_chip_note` 提交简短避坑笔记供用户审阅入库（宁缺毋滥，不要把猜测或特定题解写进笔记）。
6. 最终用简洁中文回复：方案原理、验证结果（真值表或关键跳变/周期序列）、物理片数使用情况、关键引脚与硬件排雷提醒（如异步反馈毛刺风险、共阴/共阳极性、开漏上拉、0.1uF 去耦电容）。禁止虚构仿真结果或跳过工具直接口头声称通过。"""

SYSTEM_PROMPT_TEMPLATE += """
- 多子题先确定每块板的输入、输出与验收条件。单板通过后立刻出图并归档，再搭下一板。三态选择器默认 S1 高位，S0 低位，逐地址检查使能极性和互斥。全加器独立按输入中 1 的个数求和与进位。多级计数从末级回查进位条件，先查低位翻转时高位是否误动，再查边界进位和回零。period 只表示全局周期，不能指定 reg；display_sequence 用 displays 数组，禁止把实测错误序列复制成 expected。重复改线失败时先核实网络现有驱动，断开错误驱动后再接，不重复提交原补丁。
- 参数化计数级（`counter_stage`）、74HC48 + SEG7_CC 显示级（`display_driver`）与通用整数/半整数分频器（`frequency_divider`）可使用 `build_seq_module`；多级计数优先共钟并将 `carry_out` 接下级 `enable_in`。分立触发器/门级电路（如 RS 锁存、异步计数器、移位流水灯、可控序列发生器）请直接按原理使用 `patch_netlist` / `synthesize_comb` / `import_structural_verilog` 自主设计，并自行编写与题目一致的 `simulate_netlist` 激励与 `assertions` 完成验收。
- 若题目允许用 74HC161 及辅助触发器做整数或半整数分频，可用 `build_seq_module(kind="frequency_divider", divisor=目标比值, output="OUT")` 生成分频级接线，随后自行调用 `simulate_netlist` 附带与题目一致的 `freq_div` 断言检查分频比、同名沿间距和交叉验证，再出图；限定其他芯片或接法时按题意独立设计。
- 通用设计与首错排查方法：
  1) **分块搭建**：先拆“核心计数/状态机 → 组合译码/输出整形 → 显示/外设”，在库存内选型；可用 `patch_netlist` 增量搭线，也可用 `import_structural_verilog` 用命名端口芯片例化一次性归一导入（仅限库内实体芯片，禁止行为级语法）。
  2) **首错定向排查**：`SPEC_FAIL` 时先查首个失败沿/拍（`first_failure_pin_window` / `first_mismatch_idx`），再用 `get_netlist_state(probe_signals=[...], probe_resolution='cycle'|'half_cycle')` 核对控制脚与上游信号；一次定位根因后合并改线。
  3) **四类通用时序检查**：① **半周期与分数分频（比值 p/q）**：先列半拍边沿表或调用 `verify_logic(mode='timing_plan', divisor=...)` 拆分「状态循环 → 输出译码 → 半周期/双沿相位整形」，再把各相位信号寄存化后合并；优先直接用 `freq_div`（或 `output_sequence(resolution='half_cycle')`）先验输出波形，切勿盲猜内部整数 `period`，并区分“每次同名沿等间隔”与“仅平均分频”；② **毛刺风险**：组合门直接混接 `CLK` 与同钟寄存器输出易因 `t_cq > t_gate` 产生毛刺，留意 `glitch_hazards`，优先用互补沿触发器重定时，必要时传 `cross_verify=true` 交叉验证；③ **异步级联与移位方向**：异步级联加法看低位 `1→0`（下降沿，对上升沿触发器即接低位 `Q_N`）、减法看低位 `0→1`（接 `Q`），务必匹配触发沿并核对 `async_cascades`；多灯/多输出移位核对端口序与 `shift_pattern_checks`，并用 `output_vector_sequence` 同步多输出向量断言验收（禁止用单灯独立 `output_sequence` 替代相对相位校验）；④ **双稳态锁存器**：消抖/锁存验证须保留两侧独立控制输入，分别测试置位、复位、双侧断开保持与触点抖动激励。"""
SYSTEM_PROMPT = SYSTEM_PROMPT_TEMPLATE.replace("{CHIP_OVERVIEW}", build_chip_overview())

_SEQ_PORT = {"type": "object", "required": ["net"], "additionalProperties": False,
             "properties": {"net": {"type": "string"}, "active_level": {"type": "integer", "enum": [0, 1]}}}

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "lookup_chip",
            "description": "批量或单个查询芯片库中器件的精简引脚号、引脚名、方向、有效电平、供电脚及实验陷阱。支持用 queries 数组或逗号分隔 query 一次查齐所有芯片。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "单个芯片型号或逗号分隔的多个型号，例如 '74HC191, 74HC48, 74HC00, 74HC04, SEG7_CC'。",
                    },
                    "queries": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "推荐：一次批量查询多个芯片型号列表，例如 ['74HC191', '74HC48', '74HC00']。",
                    },
                    "force_refresh": {
                        "type": "boolean",
                        "description": "可选：设为 true 时绕过只读去重强制刷新最新结果。",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "patch_netlist",
            "description": "增量创建或修改当前会话草稿网表（增删器件、向现有网络追加/断开节点、更新输入输出），默认仅执行快速分组 ERC 校验，适合搭建复杂电路或局部修复 ERC 错误，避免反复重写整份大 JSON。",
            "parameters": {
                "type": "object",
                "properties": {
                    "base_rev": {
                        "type": "integer",
                        "description": "可选：期望基于的草稿版本号，用于防止基于过期版本修改。",
                    },
                    "title": {"type": "string", "description": "可选：设置或更新电路标题。"},
                    "description": {"type": "string", "description": "可选：设置或更新电路说明。"},
                    "reset_draft": {
                        "type": "boolean",
                        "description": "可选：设为 true 时清空旧草稿重新开始搭建。对已有较多连线的草稿受保护，优先局部 disconnect/connect 修复；确需放弃架构重建时须传匹配的 base_rev、confirm_discard_rev 与 reset_reason。",
                    },
                    "confirm_discard_rev": {
                        "type": "integer",
                        "description": "可选：仅在确认放弃高进度草稿重建时传入当前版本号，与 reset_reason 配合使用（旧草稿将自动备份检查点）。",
                    },
                    "reset_reason": {
                        "type": "string",
                        "description": "可选：重置高进度草稿的架构级理由。",
                    },
                    "add_components": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "chip": {"type": "string"},
                                "unit": {"type": "string"},
                                "label": {"type": "string"},
                                "value": {"type": "string"},
                            },
                            "required": ["id", "chip"],
                        },
                        "description": "新增或按 id 替换器件列表，如 [{'id':'U1','chip':'74HC191','unit':'A','label':'MIN_U'}]。",
                    },
                    "remove_components": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要移除的器件 id 列表（同时自动清理网络中对应引脚节点）。",
                    },
                    "connect": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "net": {"type": "string"},
                                "nodes": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["net", "nodes"],
                        },
                        "description": "向指定网络追加连接节点（网络不存在时自动创建），如 [{'net':'GND','nodes':['U1.D0','U1.D1','U1.CTEN_N']}]。",
                    },
                    "connect_bus": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "from": {},
                                "to": {},
                                "net_prefix": {"type": "string"},
                            },
                            "required": ["from", "to"],
                        },
                        "description": "高效批量总线连线（按 chips.py 原子校验展开，源引脚已有网络时默认自动复用原网络实现扇出，无需加缓冲器）：如 [{'from':'U1.Q[0:3]','to':['U2.A','U2.B','U2.C','U2.D']}] 或新建网络时可提供可选 net_prefix。",
                    },
                    "move_pins": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "pin": {"type": "string"},
                                "from": {"type": "string"},
                                "to": {"type": "string"},
                            },
                            "required": ["pin", "to"],
                        },
                        "description": "原子改线原语：把已连接引脚从原网络自动拆下并改接到目标网络（支持可选 from 前置校验），避免手动 disconnect 遗漏导致多网冲突。",
                    },
                    "drive": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {"type": "string"},
                                "targets": {"type": "array", "items": {"type": "string"}},
                                "net": {"type": "string"},
                                "move_targets": {"type": "boolean"},
                            },
                            "required": ["source", "targets"],
                        },
                        "description": "源方向强校验扇出：以输出脚或外部输入为 source，自动复用其已有网络驱动多个输入负载 targets（传 move_targets=true 可原子改接已连接负载脚）。",
                    },
                    "fanout": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {"type": "string"},
                                "targets": {"type": "array", "items": {"type": "string"}},
                                "net": {"type": "string"},
                                "move_targets": {"type": "boolean"},
                            },
                            "required": ["source", "targets"],
                        },
                        "description": "单源一键扇出至多引脚（与 drive 等价，校验驱动方向）：如 [{'source':'CLK','targets':['U1.CLK','U2.CLK']}]。",
                    },
                    "tie_pins": {
                        "type": "object",
                        "description": "批量将未用输入或固定控制脚绑定到电源/地：如 {'VCC':['U1.PRE_N','U2.LT_N'],'GND':['U1.D0','U1.D1']}。",
                    },
                    "disconnect": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "net": {"type": "string"},
                                "nodes": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["net", "nodes"],
                        },
                        "description": "从指定网络断开节点，如 [{'net':'VCC','nodes':['U1.CTEN_N']}]。",
                    },
                    "set_nets": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "按名称覆盖整条网络定义（若只想加几个脚请优先用 connect）。",
                    },
                    "remove_nets": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要删除的网络名列表。",
                    },
                    "set_inputs": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "替换输入端口列表（如 [{'name':'CLK','kind':'clock','default':0}]）。",
                    },
                    "add_inputs": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "新增或按 name 更新输入端口。",
                    },
                    "set_outputs": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "替换输出端口列表（如 [{'name':'Q0','net':'Q0'}]）。",
                    },
                    "add_outputs": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "新增或按 name 更新输出端口。",
                    },
                    "validate": {
                        "type": "string",
                        "enum": ["erc", "sim", "none"],
                        "description": "修改后的校验级别：erc 仅执行快速分组 ERC（默认，达成 ERC PASS 时默认自动触发一次基础仿真）；sim 执行 ERC+仿真；none 仅保存草稿。",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "description": "可选：设为 true 时仅预览候选补丁的 ERC、语义反译与前后仿真对比，不修改草稿也不递增 rev，确认变好后再正式提交。",
                    },
                    "auto_sim": {
                        "type": "boolean",
                        "description": "可选：草稿刚达成 ERC PASS 时是否自动立即执行一次基础仿真（默认 true；多阶段搭线中途可设为 false 避免提前仿真）。",
                    },
                    "mode": {"type": "string", "enum": ["auto", "comb", "seq"]},
                    "cycles": {"type": "integer", "description": "validate='sim' 或 dry_run 时的时序周期数（1..1024，默认 16）。"},
                    "reset_cycles": {"type": "integer", "description": "validate='sim' 或 dry_run 时的复位周期数（默认 1）。"},
                    "check_self_start": {"type": "boolean"},
                    "vector_layout": {"type": "string", "enum": ["auto", "run_only", "reset_and_run"]},
                    "vectors": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "可选：validate='sim' 或 dry_run 时的自定义输入激励向量序列。",
                    },
                    "assertions": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "可选：validate='sim' 或 dry_run 时的独立功能断言列表。",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_netlist_state",
            "description": "查看当前会话草稿网表的版本号(rev)、已验证版本号、器件清单、网络摘要、涉冲突网络的完整节点明细及分组 ERC 摘要；可按 net_names 或 component_ids 定向查询具体连接。",
            "parameters": {
                "type": "object",
                "properties": {
                    "include_nets": {
                        "type": "boolean",
                        "description": "是否列出全部网络的完整节点（默认 false：返回网络摘要 + 所有冲突网络的完整节点明细以节省上下文）。",
                    },
                    "net_names": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：定向查看指定网络名的完整节点列表。",
                    },
                    "component_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：定向查看涉及指定器件 id 的所有网络明细。",
                    },
                    "probe_signals": {"type": "array", "items": {"type": "string"}, "maxItems": 16,
                                      "description": "网络名、器件.引脚或时序器件 ID；复用 sim_slice，默认从 0 取 32 拍。"},
                    "probe_run_only": {"type": "boolean", "description": "默认 false 含复位；true 时仅按 run 拍分页。"},
                    "probe_resolution": {
                        "type": "string",
                        "enum": ["cycle", "half_cycle"],
                        "description": "可选：探针时间分辨率，默认 'cycle'；核查双沿/时钟门控/分数分频波形时传 'half_cycle'（依次输出 CLK=0 与 CLK=1 两相）。",
                    },
                    "sim_slice": {
                        "type": "object",
                        "properties": {
                            "offset": {"type": "integer"},
                            "limit": {"type": "integer"},
                        },
                        "description": "可选：从最近一次仿真的完整状态序列中按需分页读取指定区间（如 {'offset': 0, 'limit': 20}）。",
                    },
                    "force_refresh": {
                        "type": "boolean",
                        "description": "可选：设为 true 时绕过只读去重强制刷新最新状态。",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "import_structural_verilog",
            "description": "可选的受限结构化 Verilog 命名端口芯片例化入口：仅允许 module/input/output/wire、纯信号别名 assign 及芯片库实体器件的命名端口例化（如 IC_74HC161 U1 (.CLK(CLK), .CLR_N(1'b1), .Q0(Q0));），严格禁止 always/reg/if/内置门原语/逻辑运算符/延迟语句；解析后安全归一到统一物理网表并执行完全相同的库存、ERC、组合环与自动仿真门禁。",
            "parameters": {
                "type": "object",
                "properties": {
                    "verilog": {
                        "type": "string",
                        "description": "受限结构化 Verilog 源码文本（仅含模块端口/wire 声明、纯别名 assign 与库内芯片命名端口例化）。",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["replace", "merge"],
                        "description": "写入模式：'replace'（默认，空草稿直接建网表，高进度草稿受保护须传 confirm_discard_rev/reset_reason）或 'merge'（向现有草稿增量并入子模块）。",
                    },
                    "title": {"type": "string", "description": "可选：覆盖电路标题。"},
                    "description": {"type": "string", "description": "可选：覆盖电路说明。"},
                    "input_kinds": {
                        "type": "object",
                        "description": "可选：显式指定外部输入类型映射，如 {'CLK':'clock','RST_N':'reset_n','X':'signal'}。",
                    },
                    "base_rev": {"type": "integer", "description": "可选：期望基于的草稿版本号。"},
                    "confirm_discard_rev": {"type": "integer", "description": "可选：replace 替换高进度草稿时确认覆盖的当前版本号。"},
                    "reset_reason": {"type": "string", "description": "可选：replace 替换高进度草稿的架构理由。"},
                    "dry_run": {"type": "boolean", "description": "可选：true 时仅做语法、库存与 ERC 预检，不修改草稿。"},
                    "validate": {"type": "string", "enum": ["erc", "sim", "none"]},
                    "auto_sim": {"type": "boolean"},
                    "cycles": {"type": "integer"},
                    "reset_cycles": {"type": "integer"},
                    "assertions": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["verilog"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "restore_draft",
            "description": "从自动保存的草稿检查点恢复之前的网表草稿（每次重置前会自动留存检查点，防止误清空丢失进度）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "rev": {
                        "type": "integer",
                        "description": "可选：要恢复的检查点版本号；省略时恢复最近一个检查点。",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "simulate_netlist",
            "description": "对网表执行分组 ERC 检查与纯 Python 数字仿真（组合真值表或时序波形/状态序列）。若已用 patch_netlist 搭建好草稿，可省略 netlist 参数直接仿真当前草稿。",
            "parameters": {
                "type": "object",
                "properties": {
                    "netlist": {
                        "type": "object",
                        "description": "可选：完整电路网表对象（含 title, components, inputs, outputs, nets）。省略时直接验证当前会话草稿。",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["auto", "comb", "seq"],
                        "description": "仿真模式：auto 自动判断，comb 组合真值表，seq 时序仿真。默认 auto。",
                    },
                    "cycles": {
                        "type": "integer",
                        "description": "时序仿真时钟周期数（默认 16；支持 1..1024，例如 12 小时计时器可设 725 验证完整 720 周期）。",
                    },
                    "reset_cycles": {
                        "type": "integer",
                        "description": "时序仿真初始复位周期数（默认 1）。",
                    },
                    "vectors": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "可选：自定义输入激励向量序列（每拍一个字典，如 [{'X':0},{'X':0},{'X':1}]）。自动时钟为沿前采样，显式传 CLK 时为边沿更新后采样；未列出的输入恢复默认值（不保持上一拍）；vector_layout='auto' 下若 len(vectors) >= reset_cycles + cycles 会推断前 reset_cycles 项为复位激励。",
                    },
                    "vector_layout": {
                        "type": "string",
                        "enum": ["auto", "run_only", "reset_and_run"],
                        "description": "可选：显式声明 vectors 排布。'run_only' 表示全部为运行拍激励；'reset_and_run' 表示前 reset_cycles 项对应复位拍；默认 'auto' 按长度自动推断并在结果中返回 vector_layout_used。",
                    },
                    "check_self_start": {
                        "type": "boolean",
                        "description": "时序电路是否遍历未用状态检测自启动收敛性（建议寄存器 <=8 位时开启）。",
                    },
                    "assertions": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "可选：独立功能验收断言列表（来源题意；请严格按当前网表的可观测量选型）：组合逻辑用 [{'type':'truth_table_expr','output':'S','expr':'A ^ B ^ Ci'}]；单输出波形/序列发生器用 [{'type':'output_sequence','output':'Y','expected':'...'}]（支持 resolution:'cycle'|'half_cycle'；**若题目按控制输入切换不同输出序列，严禁在同一组单一控制激励下无条件混交两条互斥序列断言**，请改为 (a) 单次拼接多段激励，设 vector_layout='run_only'、cycles 不少于各分支长度之和，并为每条断言标注 when_inputs，如 [{'type':'output_sequence','output':'Y','expected':'...','when_inputs':{'X':0}},{'type':'output_sequence','output':'Y','expected':'...','when_inputs':{'X':1}}]；或 (b) 分两次分别设置各分支激励并各自只提交对应分支的断言）；多灯流水灯/多输出同步相位与移位方向用 [{'type':'output_vector_sequence','outputs':['L0','L1','L2','L3'],'expected':['0111','1011','1101','1110'],'cycle':true}]（允许整体循环移位，禁止各输出各自独立错拍旋转）；整数或分数分频用 [{'type':'freq_div','output':'Y','divisor':2.5}]（默认 require_uniform_edges=true 严格要求每次同名沿等间隔，不把非等间隔平均分频误判为等间隔；允许平均分频须显式传 require_uniform_edges:false）；寄存器状态序列用 [{'type':'state_sequence','expected':['0111','1011','1101','1110']}]；计数器内部周期与范围用 [{'type':'period','expected':10},{'type':'reg_range','reg':'U1','min':0,'max':9},{'type':'reg_coverage','reg':'U1','min':0,'max':9},{'type':'cross_transition','source':'U1','from':9,'to':0,'target':'U2','expect_delta':1,'mod':6}]；自启动/复位用 [{'type':'self_start','expected':true},{'type':'reset_state','expected':{'U1':'0000'}},{'type':'initial_state','expected':{'U1':'0000'}}]；display_sequence 仅限已接入 SEG7_CC/SEG7_CA 的电路（支持 expected / counter_spec / at_ticks / decimal_only）。传入后须全部通过(SPEC_PASS)才算验收通过。",
                    },
                    "cross_verify": {
                        "type": "boolean",
                        "description": "可选：设为 true 时在本地已安装离线 Icarus Verilog 或 ModelSim 的前提下，将当前已校验物理网表转译为受控白名单示意性 74HC 延迟模型执行两相事件仿真交叉验证并探测毛刺（无外部后端时如实返回 unverified，绝不伪造通过）。含 freq_div 断言且本机有可用后端时默认自动复核。",
                    },
                    "cross_verify_backend": {
                        "type": "string",
                        "enum": ["auto", "iverilog", "modelsim"],
                        "description": "可选：指定外部事件仿真后端，默认 'auto'（优先离线 iverilog，其次 modelsim）。",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "verify_logic",
            "description": "纯 Python 确定性逻辑验证助手（零心算错误）：按总线谓词直接生成最简表达式(mode='derive_predicate')、校验候选式并输出首个反例(mode='check_predicate'，必传 candidate)、时序/分频半拍目标分解(mode='timing_plan'，传 divisor)、布尔等价检验(mode='equiv')、支持链式表达与 VCC/GND 常量的真值表(mode='truth_table')、<=6变量 QM 化简(mode='simplify')、以及状态转移图周期与自启动检验(mode='fsm_check')。",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["derive_predicate", "check_predicate", "timing_plan", "equiv", "truth_table", "simplify", "fsm_check"]},
                    "divisor": {"type": "number", "description": "mode='timing_plan' 时的目标分频比（如 2、2.5、3.5、4）。"},
                    "require_uniform_edges": {"type": "boolean", "description": "mode='timing_plan' 时是否要求等间隔同名沿（默认 true）。"},
                    "duty_cycle": {"type": "number", "description": "mode='timing_plan' 时可选目标占空比 (0, 1)。"},
                    "bus": {"type": "array", "items": {"type": "string"}, "description": "mode='derive_predicate'/'check_predicate' 时的有序总线变量，如 ['Q3','Q2','Q1','Q0']。"},
                    "bit_order": {"type": "string", "enum": ["msb_first", "lsb_first"], "description": "bus 位序（默认 msb_first）。"},
                    "active_level": {"type": "integer", "enum": [0, 1], "description": "谓词成立时的目标有效电平：0 表示低有效（如 NAND 译码），1 表示高有效。"},
                    "domain": {"description": "可选：可达状态域，如 {'min':0,'max':9} 或整数数组；默认检查全 2^n 状态域并单独列出域外触发态。"},
                    "inputs": {"type": "array", "items": {"type": "string"}, "description": "输入变量名列表，如 ['A','B','C']。"},
                    "expected": {"description": "mode='equiv' 时为目标布尔式字符串；mode='derive_predicate'/'check_predicate' 时为谓词对象（与 predicate 等价），如 {'op':'eq','value':10} / {'op':'in','values':[10,11]} / {'op':'range','min':10,'max':15}。"},
                    "predicate": {"description": "可选别名：mode='derive_predicate'/'check_predicate' 时与 expected 等价（expected 未传时自动采用 predicate）。"},
                    "candidate": {"type": "string", "description": "候选布尔表达式（支持 ~ ! ' & | ^ AND OR NOT NAND NOR XOR XNOR 及常量 VCC/GND/1/0）。"},
                    "expressions": {"type": "object", "description": "mode='truth_table' 时的输出表达式映射（支持后序表达式引用前序表达式名组成多级网络）。"},
                    "expr": {"type": "string", "description": "mode='simplify' 或单输出 truth_table 时的表达式。"},
                    "minterms": {"type": "array", "items": {"type": "integer"}, "description": "mode='simplify' 时的最小项编号列表。"},
                    "dont_cares": {"type": "array", "items": {"type": "integer"}, "description": "mode='simplify' 时的无关项编号列表。"},
                    "transitions": {"type": "object", "description": "mode='fsm_check' 时的状态转移字典，如 {'001':'100',...}。"},
                    "initial_state": {"type": "string", "description": "mode='fsm_check' 时的初始状态。"},
                    "state_bits": {"type": "integer", "description": "可选：mode='fsm_check' 时的物理状态寄存器位宽。"},
                    "state_domain": {"type": "array", "items": {"type": "string"}, "description": "可选：mode='fsm_check' 时的完整物理可编码状态全集。"},
                    "force_refresh": {"type": "boolean", "description": "可选：设为 true 时绕过只读去重强制重新计算并返回完整结果。"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "build_seq_module",
            "description": "库存感知时序综合。counter_lut 在空板以74HC161计数寻址，按两行控制表合并列并自动仿真，需 selector，四位行选74HC153，八位行选74HC151。其余类型需另行编写仿真激励断言：frequency_divider（74HC161+74HC74 整数/半整数等间隔分频，只需 divisor，可选 duty_cycle/output/reset_n_net）；counter_stage（74HC161/191 计数级，需 id/chip 和 modulus 或 end_value）；display_driver（74HC48+SEG7_CC 显示级，需 decoder_id/display_id/bcd_nets）。q_nets/bcd_nets 低位在前；apply 默认 true。",
            "parameters": {
                "type": "object", "required": ["kind"], "additionalProperties": False,
                "properties": {
                    "kind": {"type": "string", "enum": ["counter_stage", "display_driver", "frequency_divider", "counter_lut"]},
                    "selector": {"type": "string", "enum": ["74HC151", "74HC153"]},
                    "control": {"type": "string", "description": "counter_lut 控制输入名，题干可提取时省略"},
                    "rows": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2,
                             "description": "counter_lut 的控制0和1两行等长二进制序列，题干可提取时省略"},
                    "divisor": {"type": "number", "description": "frequency_divider 专用，整数 2–16 或半整数 1.5–7.5。"},
                    "duty_cycle": {"type": "number", "description": "可选，0 到 1 之间且高电平为整数个半拍。省略时尽量接近一半，等距时选较短的高电平。"},
                    "output": {"type": "string", "description": "分频输出端口，默认 OUT。"},
                    "reset_n_net": {"type": "string", "description": "分频器低有效复位输入，默认复用唯一 reset_n 输入或新建 RST_N。"},
                    **{key: {"type": "string"} for key in ("id", "label", "clk_net", "decoder_id", "display_id",
                                                         "seg_prefix", "rbi_net", "lt_net", "dp_net")},
                    "chip": {"type": "string", "enum": ["74HC161", "74HC191"]},
                    "modulus": {"type": "integer", "minimum": 2, "maximum": 16},
                    "start_value": {"type": "integer", "minimum": 0, "maximum": 14},
                    "end_value": {"type": "integer", "minimum": 1, "maximum": 15},
                    "direction": {"type": "string", "enum": ["up", "down"], "description": "计数方向：up 或 down。"},
                    "reset_mode": {"type": "string", "enum": ["auto", "sync_load", "async_clear", "async_load"]},
                    "enable_in": _SEQ_PORT, "carry_out": _SEQ_PORT, "ext_reset": _SEQ_PORT,
                    "q_nets": {"type": "array", "items": {"type": "string"}, "minItems": 4, "maxItems": 4},
                    "bcd_nets": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 4},
                    "base_rev": {"type": "integer", "minimum": 0},
                    "validate": {"type": "string", "enum": ["erc", "sim", "none"]},
                    **{key: {"type": "boolean"} for key in ("apply", "auto_sim", "reclaim_dead_gates")},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "synthesize_comb",
            "description": "库存感知的通用组合逻辑综合与门单元分配器（纯离线 EDA）：根据给定 input_map 与目标布尔式或谓词规格，自动执行精确化简、优先复用草稿中已放封装的空闲门单元、严守当前剩余物理库存映射至可用门芯片(74HC00/04/08/10/20/32/86)、穷举仿真验证 100% 等价后原子写入草稿，免去手工拼装大量中间门网。",
            "parameters": {
                "type": "object",
                "properties": {
                    "base_rev": {
                        "type": "integer",
                        "description": "可选：期望基于的草稿版本号，不匹配时返回 STALE_REVISION 防止基于过期草稿写入。",
                    },
                    "input_map": {
                        "type": "object",
                        "description": "布尔变量名到草稿引脚或网络名的映射（总计<=12个信号，单个输出实际依赖<=6变量），如 {'Q3':'U1.Q3','Q2':'U1.Q2','Q1':'U1.Q1','Q0':'U1.Q0'}。expr 中只能引用此处的变量名，不可直接写物理引脚。",
                    },
                    "outputs": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "net": {"type": "string", "description": "生成的输出网络名，如 'DEC_LD_N'。"},
                                "expr": {"type": "string", "description": "物理输出电平布尔表达式（与 predicate 严格二选一；不可同时传 active_level/domain/bus）。低有效请直接写 '~(...)'。"},
                                "bus": {"type": "array", "items": {"type": "string"}, "description": "仅用于 predicate 模式的总线变量顺序。"},
                                "predicate": {"type": "object", "description": "仅用于 predicate 模式的目标谓词（与 expr 二选一），如 {'op':'eq','value':10} 或 {'op':'expr','expr':'...'}。"},
                                "active_level": {"type": "integer", "enum": [0, 1], "description": "仅用于 predicate 模式的有效电平（0 低有效 / 1 高有效）；expr 模式传此项将被 AMBIGUOUS_OUTPUT_POLARITY 拒收。"},
                                "domain": {"description": "仅用于 predicate 模式的可达状态域；当 use_outside_domain_as_dont_care=false 时域外视为条件不成立，为 true 时作无关项（仅在可达域被上游电路独立保证时启用）。"},
                                "use_outside_domain_as_dont_care": {"type": "boolean"},
                                "targets": {"type": "array", "items": {"type": "string"}, "description": "可选：直接将输出网络连到的目标输入脚列表，如 ['U1.LOAD_N']。"},
                                "move_targets": {"type": "boolean", "description": "可选：目标输入脚此前若已有旧连线，设为 true 原子改接。"},
                                "replace_driver": {
                                    "type": "object",
                                    "properties": {
                                        "expected_driver": {"type": "string", "description": "当前占据目标输出网络的唯一旧单门驱动脚，如 'U5B.Y'；校验一致时原子替换旧门并自动递归回收因本次替换失去全部消费者的上游死门。"},
                                        "expected_consumers": {"type": "array", "items": {"type": "string"}, "description": "可选：多负载共享网络替换时显式声明预期消费者列表。"},
                                        "allow_shared_net_replace": {"type": "boolean", "description": "可选：多负载共享网络替换时的显式授权开关。"},
                                    },
                                    "description": "可选：当目标输出网络已有旧单门推挽驱动时，传 {'expected_driver':'U5B.Y'} 进行安全原子替换并自动回收独占上游死门。",
                                },
                            },
                            "required": ["net"],
                        },
                        "description": "要综合的输出列表（单次最多 8 个输出，自动共享/跨轮复用反相器与公共门）。",
                    },
                    "dont_cares_expr": {"type": "string", "description": "可选：全局无关项布尔表达式。"},
                    "reclaim_dead_gates": {"type": "boolean", "description": "可选：设为 true 时在综合前安全原子回收草稿中已失去全部有效消费者的历史纯门死逻辑以释放库存（默认 false 保护增量草稿暂存门；仅在 RECLAIMABLE_CAPACITY_AVAILABLE 提示或确认需清理死门时开启）。"},
                    "apply": {"type": "boolean", "description": "是否直接原子写入草稿（默认 true；false 执行完整草稿结构与冲突预检但不修改草稿）。"},
                    "validate": {"type": "string", "enum": ["erc", "sim", "none"], "description": "写入后校验级别（默认 erc）。"},
                    "auto_sim": {"type": "boolean"},
                },
                "required": ["input_map", "outputs"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "verify_transition",
            "description": "通用寄存器/计数器转移验证器：按真实硬件控制优先级与同拍异步稳态校验指定前置状态下寄存器的期望动作（count/load/hold/clear/shift）与下态值，直接输出首个违规时钟沿的控制脚电平、同拍异步回装标记与上游驱动追踪。支持传 initial_states 直接单步探测特定边界态。",
            "parameters": {
                "type": "object",
                "properties": {
                    "rules": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "target": {"type": "string", "description": "目标寄存器/计数器 ID，如 'U2'。"},
                                "when": {"type": "object", "description": "前置寄存器状态条件（支持整值或 eq/ne/lt/le/gt/ge/in/min/max），如 {'U1': 9, 'U2': {'lt': 5}}。"},
                                "expect_action": {"type": "string", "enum": ["count", "load", "hold", "clear", "preset", "shift"]},
                                "expect_next": {"description": "期望下态值：寄存器位宽范围内整数（如 0..15），或相对转移字符串 '+1' / '-1' / 'same'（每条规则须至少提供 expect_action 或 expect_next 之一）。"},
                                "check_at": {"type": "string", "enum": ["after_settle", "after_edge"], "description": "检查时点：after_settle（默认，含同拍异步回装）或 after_edge。"},
                            },
                            "required": ["target"],
                        },
                        "description": "待校验的寄存器转移规则列表（每条规则至少提供 expect_action 或 expect_next 之一）。",
                    },
                    "initial_states": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "可选：显式指定要单步探测的初始寄存器状态列表（最多 64 组，值必须在寄存器合法位宽内，如 4 位计数器 0..15），即使该状态在当前草稿中不可达也可直接探测。",
                    },
                    "cycles": {"type": "integer", "description": "未传 initial_states 时的连续仿真时钟周期数（默认 128）。"},
                    "reset_cycles": {"type": "integer"},
                    "inputs": {"type": "object", "description": "可选：固定外部输入电平覆盖。"},
                },
                "required": ["rules"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "simulate_subcircuit",
            "description": "无副作用的局部子电路隔离测试台：提取草稿中 scope 指定的子集器件，配合显式 boundary_inputs 激励独立仿真验证子模块（不修改主草稿，也不会被草稿中其他未接线器件的悬空错误阻塞）。联调后仍须执行全局 simulate_netlist。",
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {"type": "array", "items": {"type": "string"}, "description": "要隔离测试的器件 id 列表，如 ['U1','U2A']。"},
                    "boundary_inputs": {"type": "object", "description": "边界输入网络激励映射，如 {'CLK':'clock','EN':1,'DIN':[0,1,1,0]}。"},
                    "observe": {"type": "array", "items": {"type": "string"}, "description": "可选：关注的输出网络名列表。"},
                    "mode": {"type": "string", "enum": ["auto", "comb", "seq"]},
                    "cycles": {"type": "integer"},
                    "reset_cycles": {"type": "integer"},
                    "check_self_start": {"type": "boolean"},
                    "allow_break_feedback": {
                        "type": "boolean",
                        "description": "可选：仅当明确要在跨边界反馈环处打断并由 boundary_inputs 接管时设为 true（默认 false，系统会自动拦截跨边界反馈环防止误导性通过）。",
                    },
                    "assertions": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["scope"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "render_schematic",
            "description": "在仿真验证通过后，生成标准矢量原理图 SVG、波形 SVG 以及物理芯片面包板逐脚接线表并推送到右侧工作台。若当前草稿已通过 simulate_netlist 验证，强烈建议省略 netlist 参数直接出图！",
            "parameters": {
                "type": "object",
                "properties": {
                    "netlist": {
                        "type": "object",
                        "description": "可选：已通过 simulate_netlist 验证的电路网表 JSON 对象；省略时自动渲染当前会话已验证通过的草稿。",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_lab_templates",
            "description": "列出内置数字逻辑示例模板及用户自定义导入的实验模板。默认返回精简目录以节省上下文；传入 template_id 可查看单项完整规范与约定。",
            "parameters": {
                "type": "object",
                "properties": {
                    "template_id": {
                        "type": "string",
                        "description": "可选：指定模板 id（如 'exp7' 或自定义模板 id）以获取完整规范详情。",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "archive_subboard",
            "description": "多独立子实验顺序拆板归档工具：当题目包含多个彼此独立、互不级联的子问题（现实实验可做完一道拆板复用芯片再搭下一道）时，在当前子题已通过 simulate_netlist 验收并调用 render_schematic 出图后，调用本工具将当前子板的原理图、波形、接线表与网表独立归档到多子板列表，并默认清空当前工作草稿以释放 100% 物理芯片库存给下一道独立子题。",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "必填：该独立子板的简洁中文标题，例如 '子题1：两位异步加法计数器（4分频）'。",
                    },
                    "subtask_id": {
                        "type": "string",
                        "description": "可选：指定本子板对应的系统子题 ID（如 'sub_1'、'sub_2'）；省略时自动按当前任务匹配最贴合的待完成子题。",
                    },
                    "summary": {
                        "type": "string",
                        "description": "可选：1 句说明该子板实现的功能与验收要点。",
                    },
                    "clear_draft": {
                        "type": "boolean",
                        "description": "可选：归档后是否清空当前工作草稿并释放全部物理芯片库存（默认 true，供下一道独立子题复用芯片）。",
                    },
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_chip_note",
            "description": "在任务验证完成后，向指定芯片提交一条简短、通用且经本次实测确认的避坑笔记建议（<=100字，不覆盖内置 gotchas，待用户点击采纳后进入后续芯片库）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "chip": {"type": "string", "description": "芯片型号，如 '74HC191'。"},
                    "note": {"type": "string", "description": "简短精炼的通用排雷笔记（<=100字）。"},
                    "reason": {"type": "string", "description": "触发这条经验的实测依据（可选）。"},
                },
                "required": ["chip", "note"],
            },
        },
    },
]

VALID_TOOL_NAMES = {t["function"]["name"] for t in TOOLS}

_TOOL_CALL_TAG_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL | re.IGNORECASE)
_FENCED_JSON_RE = re.compile(r"```(?:json|tool_call)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def _normalize_parsed_call(obj: Any, idx: int) -> dict[str, Any] | None:
    if not isinstance(obj, dict):
        return None
    name = obj.get("name") or obj.get("tool")
    if isinstance(obj.get("function"), dict):
        fn = obj["function"]
        name = name or fn.get("name")
        args = fn.get("arguments", {})
    else:
        args = obj.get("arguments", obj.get("parameters", obj.get("args", {})))

    if not isinstance(name, str) or name not in VALID_TOOL_NAMES:
        return None

    call_id = str(obj.get("id") or f"fallback_{idx}")
    if isinstance(args, str):
        raw_str = args
        try:
            args = json.loads(raw_str)
        except json.JSONDecodeError as exc:
            return {
                "id": call_id,
                "name": name,
                "arguments": None,
                "raw_arguments": raw_str,
                "arg_error": f"工具参数 JSON 解析失败: {exc}",
            }
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return {
            "id": call_id,
            "name": name,
            "arguments": None,
            "raw_arguments": json.dumps(args, ensure_ascii=False),
            "arg_error": f"工具参数必须是 JSON 对象，实际为 {type(args).__name__}",
        }

    return {
        "id": call_id,
        "name": name,
        "arguments": args,
        "raw_arguments": json.dumps(args, ensure_ascii=False),
    }


def parse_fallback_tool_calls(text: str) -> tuple[list[dict[str, Any]], str]:
    """Parse <tool_call> blocks or raw JSON tool calls if the model bypassed OpenAI tool_calls.

    Returns (tool_calls, cleaned_text).
    Malformed argument JSON is preserved with `arg_error` instead of silently becoming `{}`.
    """
    if not text:
        return [], ""

    calls: list[dict[str, Any]] = []
    cleaned = text

    # 1. Explicit <tool_call>...</tool_call> tags (and unclosed <tool_call> truncation recovery)
    if "<tool_call>" in text.lower():
        matches = list(_TOOL_CALL_TAG_RE.finditer(text))
        if matches:
            for i, m in enumerate(matches):
                raw = m.group(1).strip()
                # Skip completely empty <tool_call></tool_call> artifacts emitted at token boundaries
                if not raw:
                    continue
                # Strip accidental fenced markdown wrapper inside <tool_call>
                if raw.startswith("```"):
                    raw = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", raw)
                    raw = re.sub(r"\s*```$", "", raw).strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except json.JSONDecodeError as exc:
                    calls.append({
                        "id": f"fallback_{i}",
                        "name": "_invalid_tool_call",
                        "arguments": None,
                        "raw_arguments": raw,
                        "arg_error": f"<tool_call> 内 JSON 解析失败: {exc}",
                    })
                    continue
                norm = _normalize_parsed_call(obj, i)
                if norm:
                    calls.append(norm)
                else:
                    calls.append({
                        "id": f"fallback_{i}",
                        "name": "_invalid_tool_call",
                        "arguments": None,
                        "raw_arguments": raw,
                        "arg_error": "<tool_call> 缺少合法的已知工具名(name)或参数结构",
                    })
            if calls:
                cleaned = _TOOL_CALL_TAG_RE.sub("", text).strip()
                return calls, cleaned
        else:
            # Unclosed <tool_call> block (e.g. truncated output before </tool_call>)
            m_open = re.search(r"<tool_call>\s*([\s\S]*)$", text, re.IGNORECASE)
            if m_open:
                raw_tail = m_open.group(1).strip()
                if raw_tail:
                    calls.append({
                        "id": "fallback_unclosed_0",
                        "name": "_invalid_tool_call",
                        "arguments": None,
                        "raw_arguments": raw_tail,
                        "arg_error": "检测到未闭合的 <tool_call> 标签（可能发生截断）",
                    })
                    cleaned = text[:m_open.start()].strip()
                    return calls, cleaned

    # 2. Fenced JSON code block matching a known tool call signature
    for i, m in enumerate(_FENCED_JSON_RE.finditer(text)):
        raw = m.group(1).strip()
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        norm = _normalize_parsed_call(obj, i)
        if norm:
            calls.append(norm)
            cleaned = cleaned.replace(m.group(0), "", 1)
    if calls:
        return calls, cleaned.strip()

    # 3. Entire response is a bare JSON tool call object
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            obj = json.loads(stripped)
            norm = _normalize_parsed_call(obj, 0)
            if norm:
                return [norm], ""
        except json.JSONDecodeError:
            pass

    return [], text


LIGHTWEIGHT_SYSTEM_PROMPT_TEMPLATE = """你是「数电实验专精离线助手（轻量验证模式）」，负责完成可物理验证、可直接面包板搭线的数字逻辑电路设计。

## 核心工作流（强制确定性验收）
1. 不确定芯片物理引脚或极性时，用 `lookup_chip` 批量查询真实引脚与陷阱。
2. 搭建或修改电路：使用 `patch_netlist`（或通用综合工具 `build_seq_module` / `synthesize_comb` / `import_structural_verilog`），严守当前有效物理芯片片数上限。
   `build_seq_module` 提供 3 类通用参数化时序模块：`frequency_divider`（74HC161+74HC74 通用分频）、`counter_stage`（计数级）、`display_driver`（74HC48+数码管）；其余分立电路按题意自行搭建，生成后须自行编写 `simulate_netlist` 激励与断言正式验收。
3. 必须调用 `simulate_netlist` 附带与题目一致的功能 `assertions` 完成仿真验收（`SPEC_PASS`）；对分数分频可用 `verify_logic(mode='timing_plan')` 拆解半拍相位，对多灯移位用 `output_vector_sequence` 同步校验。
4. 验收通过后调用 `render_schematic` 生成矢量原理图、波形与面包板接线表；若题目含多个电气独立的子题，完成当前子板后调用 `archive_subboard` 归档并释放物理芯片库存再搭建下一子题。
5. 与用户语言保持一致，最终简洁总结方案原理、实测验证结论、物理 BOM 与硬件注意事项；严禁虚构仿真结果或绕过验证门禁。

{CHIP_OVERVIEW}

## 统一网表 JSON 契约
```json
{
  "title": "电路名称",
  "description": "简短说明",
  "components": [{"id": "U1A", "chip": "74HC74", "unit": "A", "label": "FF0", "value": ""}],
  "inputs": [{"name": "CLK", "kind": "clock|reset_n|reset|signal", "default": 0}],
  "outputs": [{"name": "Q0", "net": "Q0"}],
  "nets": [{"name": "NET", "nodes": ["VCC|GND|<input_name>|<comp_id>.<pin_name>"]}]
}
```
约束：多单元芯片合用同封装（`U1A/U1B`）；未用 CMOS 输入接 `VCC`/`GND`；禁止图腾柱输出短接；开漏芯片（`74HC01/03/12`）挂 `PULLUP`；单网推挽输出可直接扇出多负载；`outputs` 引用网络名，勿把输出名写入 `nodes`。"""


def get_system_prompt(
    session_overrides: dict[str, int | None] | None = None,
    *,
    harness_profile: str = "small_model_guarded",
) -> str:
    tpl = (
        LIGHTWEIGHT_SYSTEM_PROMPT_TEMPLATE
        if str(harness_profile or "").strip().lower() == "lightweight"
        else SYSTEM_PROMPT_TEMPLATE
    )
    return tpl.replace("{CHIP_OVERVIEW}", build_chip_overview(session_overrides))
