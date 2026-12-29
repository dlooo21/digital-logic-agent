# -*- coding: utf-8 -*-
"""Digital Logic IC & Peripheral Library for digital-logic-agent.

100% Python 3.12 standard library, zero external dependencies.
Covers:
  - 16 standard 74HC series chips
  - 9 extended kit chips (74HC01, 74HC03, 74HC12, 74HC48, 74HC244, 74HC245, 74HC374, 74HC573, CD4007)
  - 6 peripherals (LED, RES, SEG7_CC, SEG7_CA, SW, PULLUP)
"""

from __future__ import annotations

import copy
import re
from typing import Any

import user_store

# ---------------------------------------------------------------------------
# Power net alias sets
# ---------------------------------------------------------------------------
VCC_ALIASES = frozenset({"VCC", "VDD", "+5V", "5V", "+5", "HIGH", "HI", "1", "V+"})
GND_ALIASES = frozenset({"GND", "VSS", "0V", "LOW", "LO", "0", "EARTH", "V-"})


def normalize_power_name(name: str) -> str | None:
    """Return 'VCC', 'GND', or None for a node/net name."""
    if not isinstance(name, str):
        return None
    u = name.strip().upper()
    if u in VCC_ALIASES:
        return "VCC"
    if u in GND_ALIASES:
        return "GND"
    return None


def _p(
    pin: int,
    direction: str,
    active: str = "high",
    side: str = "left",
    desc: str = "",
) -> dict[str, Any]:
    return {
        "pin": pin,
        "dir": direction,
        "active": active,
        "side": side,
        "desc": desc,
    }


def _quad_2in_gate(
    name: str,
    aliases: list[str],
    symbol_type: str,
    output_type: str,
    summary: str,
    gotchas: list[str],
    pin_order: str = "7400",
) -> dict[str, Any]:
    """Build a standard DIP-14 quad 2-input gate entry."""
    if pin_order == "7400":
        mapping = {
            "A": (1, 2, 3),
            "B": (4, 5, 6),
            "C": (9, 10, 8),
            "D": (12, 13, 11),
        }
    elif pin_order == "7401":
        # 74HC01 has output FIRST on each gate (1Y=1, 1A=2, 1B=3)!
        mapping = {
            "A": (2, 3, 1),
            "B": (5, 6, 4),
            "C": (8, 9, 10),
            "D": (11, 12, 13),
        }
    else:
        raise ValueError(f"Unknown pin_order: {pin_order}")

    out_desc = "开漏输出(需外接上拉电阻)" if output_type == "open_drain" else "推挽输出"
    units = {}
    for uid, (pa, pb, py) in mapping.items():
        units[uid] = {
            "A": _p(pa, "in", "high", "left", f"门{uid}输入A"),
            "B": _p(pb, "in", "high", "left", f"门{uid}输入B"),
            "Y": _p(py, "out", "high", "right", f"门{uid}{out_desc}"),
        }
    return {
        "name": name,
        "aliases": aliases,
        "category": "gate",
        "package_pins": 14,
        "vcc_pin": 14,
        "gnd_pin": 7,
        "symbol_type": symbol_type,
        "output_type": output_type,
        "units": units,
        "function_summary": summary,
        "gotchas": gotchas,
    }


def _triple_3in_nand(
    name: str,
    aliases: list[str],
    output_type: str,
    summary: str,
    gotchas: list[str],
) -> dict[str, Any]:
    out_desc = "开漏输出(需外接上拉电阻)" if output_type == "open_drain" else "推挽输出"
    return {
        "name": name,
        "aliases": aliases,
        "category": "gate",
        "package_pins": 14,
        "vcc_pin": 14,
        "gnd_pin": 7,
        "symbol_type": "nand",
        "output_type": output_type,
        "units": {
            "A": {
                "A": _p(1, "in", "high", "left", "门A输入A"),
                "B": _p(2, "in", "high", "left", "门A输入B"),
                "C": _p(13, "in", "high", "left", "门A输入C"),
                "Y": _p(12, "out", "high", "right", f"门A{out_desc}"),
            },
            "B": {
                "A": _p(3, "in", "high", "left", "门B输入A"),
                "B": _p(4, "in", "high", "left", "门B输入B"),
                "C": _p(5, "in", "high", "left", "门B输入C"),
                "Y": _p(6, "out", "high", "right", f"门B{out_desc}"),
            },
            "C": {
                "A": _p(9, "in", "high", "left", "门C输入A"),
                "B": _p(10, "in", "high", "left", "门C输入B"),
                "C": _p(11, "in", "high", "left", "门C输入C"),
                "Y": _p(8, "out", "high", "right", f"门C{out_desc}"),
            },
        },
        "function_summary": summary,
        "gotchas": gotchas,
    }


def _std_74_aliases(num: str, extra: list[str] | None = None) -> list[str]:
    base = [
        num,
        f"74{num}",
        f"74HC{num}N",
        f"74HCT{num}",
        f"74LS{num}",
        f"SN74HC{num}",
        f"SN74HC{num}N",
        f"HC{num}",
    ]
    if extra:
        base.extend(extra)
    return base


# ---------------------------------------------------------------------------
# Master Chip Library (25 ICs + 6 Peripherals = 31 entries)
# ---------------------------------------------------------------------------
CHIPS: dict[str, dict[str, Any]] = {
    # ==================== Course 74HC Series (16) ====================
    "74HC00": _quad_2in_gate(
        name="74HC00",
        aliases=_std_74_aliases("00"),
        symbol_type="nand",
        output_type="totem",
        summary="四2输入与非门 (Y = !(A & B))，推挽输出，DIP-14",
        gotchas=[
            "未使用的CMOS输入端禁止悬空，必须接VCC或GND",
            "两个推挽输出禁止直接短接，避免烧毁或功耗激增",
            "引脚14接VCC(+5V)，引脚7接GND，建议电源脚旁就近加0.1uF退耦电容",
        ],
        pin_order="7400",
    ),
    "74HC04": {
        "name": "74HC04",
        "aliases": _std_74_aliases("04"),
        "category": "gate",
        "package_pins": 14,
        "vcc_pin": 14,
        "gnd_pin": 7,
        "symbol_type": "not",
        "output_type": "totem",
        "units": {
            "A": {"A": _p(1, "in", "high", "left", "反相器A输入"), "Y": _p(2, "out", "high", "right", "反相器A输出")},
            "B": {"A": _p(3, "in", "high", "left", "反相器B输入"), "Y": _p(4, "out", "high", "right", "反相器B输出")},
            "C": {"A": _p(5, "in", "high", "left", "反相器C输入"), "Y": _p(6, "out", "high", "right", "反相器C输出")},
            "D": {"A": _p(9, "in", "high", "left", "反相器D输入"), "Y": _p(8, "out", "high", "right", "反相器D输出")},
            "E": {"A": _p(11, "in", "high", "left", "反相器E输入"), "Y": _p(10, "out", "high", "right", "反相器E输出")},
            "F": {"A": _p(13, "in", "high", "left", "反相器F输入"), "Y": _p(12, "out", "high", "right", "反相器F输出")},
        },
        "function_summary": "六反相器 (Y = !A)，推挽输出，DIP-14",
        "gotchas": [
            "注意第4~6组引脚顺序与1~3组镜像：9进8出、11进10出、13进12出",
            "未使用的反相器输入端必须接GND或VCC，严禁悬空引起振荡发热",
            "灌/拉电流驱动LED需串联220Ω~470Ω限流电阻",
        ],
    },
    "74HC08": _quad_2in_gate(
        name="74HC08",
        aliases=_std_74_aliases("08"),
        symbol_type="and",
        output_type="totem",
        summary="四2输入与门 (Y = A & B)，推挽输出，DIP-14",
        gotchas=[
            "引脚排布与74HC00一致(1A,1B,1Y=1,2,3)",
            "未使用输入端禁止悬空",
        ],
        pin_order="7400",
    ),
    "74HC10": _triple_3in_nand(
        name="74HC10",
        aliases=_std_74_aliases("10"),
        output_type="totem",
        summary="三3输入与非门 (Y = !(A & B & C))，推挽输出，DIP-14",
        gotchas=[
            "门A的输入C在13脚、输出Y在12脚，易与门C混淆",
            "若仅当2输入门使用，多余输入端必须接VCC(不能接GND或悬空)",
        ],
    ),
    "74HC20": {
        "name": "74HC20",
        "aliases": _std_74_aliases("20"),
        "category": "gate",
        "package_pins": 14,
        "vcc_pin": 14,
        "gnd_pin": 7,
        "symbol_type": "nand",
        "output_type": "totem",
        "units": {
            "A": {
                "A": _p(1, "in", "high", "left", "门A输入A"),
                "B": _p(2, "in", "high", "left", "门A输入B"),
                "C": _p(4, "in", "high", "left", "门A输入C"),
                "D": _p(5, "in", "high", "left", "门A输入D"),
                "Y": _p(6, "out", "high", "right", "门A输出"),
            },
            "B": {
                "A": _p(9, "in", "high", "left", "门B输入A"),
                "B": _p(10, "in", "high", "left", "门B输入B"),
                "C": _p(12, "in", "high", "left", "门B输入C"),
                "D": _p(13, "in", "high", "left", "门B输入D"),
                "Y": _p(8, "out", "high", "right", "门B输出"),
            },
        },
        "function_summary": "双4输入与非门 (Y = !(A & B & C & D))，推挽输出，DIP-14",
        "gotchas": [
            "3脚和11脚是NC(空脚)，接错线会无输出",
            "若只需2/3输入与非，多余输入必须接VCC",
        ],
    },
    "74HC32": _quad_2in_gate(
        name="74HC32",
        aliases=_std_74_aliases("32"),
        symbol_type="or",
        output_type="totem",
        summary="四2输入或门 (Y = A | B)，推挽输出，DIP-14",
        gotchas=[
            "引脚排布与74HC00一致(1A,1B,1Y=1,2,3)",
            "未使用输入端禁止悬空",
        ],
        pin_order="7400",
    ),
    "74HC74": {
        "name": "74HC74",
        "aliases": _std_74_aliases("74"),
        "category": "ff",
        "package_pins": 14,
        "vcc_pin": 14,
        "gnd_pin": 7,
        "symbol_type": "dff",
        "output_type": "totem",
        "units": {
            "A": {
                "CLR_N": _p(1, "in", "low", "bottom", "异步清零(低有效)"),
                "D": _p(2, "in", "high", "left", "数据输入D"),
                "CLK": _p(3, "in", "posedge", "left", "时钟输入(上升沿触发)"),
                "PRE_N": _p(4, "in", "low", "top", "异步置位(低有效)"),
                "Q": _p(5, "out", "high", "right", "同相输出Q"),
                "Q_N": _p(6, "out", "low", "right", "反相输出Q'"),
            },
            "B": {
                "CLR_N": _p(13, "in", "low", "bottom", "异步清零(低有效)"),
                "D": _p(12, "in", "high", "left", "数据输入D"),
                "CLK": _p(11, "in", "posedge", "left", "时钟输入(上升沿触发)"),
                "PRE_N": _p(10, "in", "low", "top", "异步置位(低有效)"),
                "Q": _p(9, "out", "high", "right", "同相输出Q"),
                "Q_N": _p(8, "out", "low", "right", "反相输出Q'"),
            },
        },
        "function_summary": "双上升沿D触发器(带异步低有效PRE_N/CLR_N)，DIP-14",
        "gotchas": [
            "PRE_N和CLR_N平时不用时必须接VCC，悬空会导致随机置位/清零",
            "PRE_N和CLR_N同时为低电平是非法/异常态(Q与Q_N同时为1)",
            "LFSR/移位寄存器若全部触发器的CLR_N都接复位信号而无PRE_N，会锁死在全0态",
            "第2组触发器引脚完全对称镜像：13(CLR_N),12(D),11(CLK),10(PRE_N),9(Q),8(Q_N)",
        ],
    },
    "74HC86": _quad_2in_gate(
        name="74HC86",
        aliases=_std_74_aliases("86"),
        symbol_type="xor",
        output_type="totem",
        summary="四2输入异或门 (Y = A ^ B)，推挽输出，DIP-14",
        gotchas=[
            "引脚排布与74HC00一致(1A,1B,1Y=1,2,3)",
            "可将一端接VCC当作可控反相器，或接GND当作缓冲器",
        ],
        pin_order="7400",
    ),
    "74HC125": {
        "name": "74HC125",
        "aliases": _std_74_aliases("125"),
        "category": "buffer",
        "package_pins": 14,
        "vcc_pin": 14,
        "gnd_pin": 7,
        "symbol_type": "tri_buf_l",
        "output_type": "tristate",
        "units": {
            "A": {
                "OE_N": _p(1, "in", "low", "top", "输出使能(低有效，高阻截止)"),
                "A": _p(2, "in", "high", "left", "输入A"),
                "Y": _p(3, "out", "high", "right", "三态输出Y"),
            },
            "B": {
                "OE_N": _p(4, "in", "low", "top", "输出使能(低有效，高阻截止)"),
                "A": _p(5, "in", "high", "left", "输入A"),
                "Y": _p(6, "out", "high", "right", "三态输出Y"),
            },
            "C": {
                "OE_N": _p(10, "in", "low", "top", "输出使能(低有效，高阻截止)"),
                "A": _p(9, "in", "high", "left", "输入A"),
                "Y": _p(8, "out", "high", "right", "三态输出Y"),
            },
            "D": {
                "OE_N": _p(13, "in", "low", "top", "输出使能(低有效，高阻截止)"),
                "A": _p(12, "in", "high", "left", "输入A"),
                "Y": _p(11, "out", "high", "right", "三态输出Y"),
            },
        },
        "function_summary": "四路低电平使能三态缓冲器 (OE_N=0 时 Y=A, OE_N=1 时 Y=Z)，DIP-14",
        "gotchas": [
            "74HC125与74HC126物理引脚排列完全一致，仅使能极性相反(125的OE_N低有效，126的OE高有效)",
            "多路三态输出挂同一总线时，必须保证任意时刻最多仅一路使能",
            "未使用的使能端OE_N接VCC使其保持高阻，输入A接GND/VCC防浮空",
        ],
    },
    "74HC126": {
        "name": "74HC126",
        "aliases": _std_74_aliases("126"),
        "category": "buffer",
        "package_pins": 14,
        "vcc_pin": 14,
        "gnd_pin": 7,
        "symbol_type": "tri_buf_h",
        "output_type": "tristate",
        "units": {
            "A": {
                "OE": _p(1, "in", "high", "top", "输出使能(高有效)"),
                "A": _p(2, "in", "high", "left", "输入A"),
                "Y": _p(3, "out", "high", "right", "三态输出Y"),
            },
            "B": {
                "OE": _p(4, "in", "high", "top", "输出使能(高有效)"),
                "A": _p(5, "in", "high", "left", "输入A"),
                "Y": _p(6, "out", "high", "right", "三态输出Y"),
            },
            "C": {
                "OE": _p(10, "in", "high", "top", "输出使能(高有效)"),
                "A": _p(9, "in", "high", "left", "输入A"),
                "Y": _p(8, "out", "high", "right", "三态输出Y"),
            },
            "D": {
                "OE": _p(13, "in", "high", "top", "输出使能(高有效)"),
                "A": _p(12, "in", "high", "left", "输入A"),
                "Y": _p(11, "out", "high", "right", "三态输出Y"),
            },
        },
        "function_summary": "四路高电平使能三态缓冲器 (OE=1 时 Y=A, OE=0 时 Y=Z)，DIP-14",
        "gotchas": [
            "74HC126与74HC125物理引脚排列完全一致(1/2/3=1OE/1A/1Y, 4/5/6=2OE/2A/2Y, 8/9/10=3Y/3A/3OE, 11/12/13=4Y/4A/4OE)",
            "OE为高电平有效(OE=1导通，OE=0高阻)，与74HC125极性相反，复用时注意使能极性",
        ],
    },
    "74HC138": {
        "name": "74HC138",
        "aliases": _std_74_aliases("138"),
        "category": "decoder",
        "package_pins": 16,
        "vcc_pin": 16,
        "gnd_pin": 8,
        "symbol_type": "ic_box",
        "output_type": "totem",
        "units": {
            "A": {
                "A": _p(1, "in", "high", "left", "地址A0(LSB)"),
                "B": _p(2, "in", "high", "left", "地址A1"),
                "C": _p(3, "in", "high", "left", "地址A2(MSB)"),
                "G2A_N": _p(4, "in", "low", "left", "使能G2A(低有效)"),
                "G2B_N": _p(5, "in", "low", "left", "使能G2B(低有效)"),
                "G1": _p(6, "in", "high", "left", "使能G1(高有效)"),
                "Y0_N": _p(15, "out", "low", "right", "译码输出Y0(低有效)"),
                "Y1_N": _p(14, "out", "low", "right", "译码输出Y1(低有效)"),
                "Y2_N": _p(13, "out", "low", "right", "译码输出Y2(低有效)"),
                "Y3_N": _p(12, "out", "low", "right", "译码输出Y3(低有效)"),
                "Y4_N": _p(11, "out", "low", "right", "译码输出Y4(低有效)"),
                "Y5_N": _p(10, "out", "low", "right", "译码输出Y5(低有效)"),
                "Y6_N": _p(9, "out", "low", "right", "译码输出Y6(低有效)"),
                "Y7_N": _p(7, "out", "low", "right", "译码输出Y7(低有效)"),
            }
        },
        "function_summary": "3-8线译码器/分配器，输出低有效最小项反码 (G1=1且G2A_N=G2B_N=0时选中Yi_N=0)，DIP-16",
        "gotchas": [
            "输出低有效，配合与非门(74HC10/74HC20)即可实现最小项之和 Σm",
            "三个使能端必须同时满足 G1=1、G2A_N=0、G2B_N=0，否则全部输出为1",
            "注意Y7_N在7脚(左下侧靠近GND)，Y0_N在15脚(右上侧靠近VCC)",
        ],
    },
    "74HC151": {
        "name": "74HC151",
        "aliases": _std_74_aliases("151"),
        "category": "mux",
        "package_pins": 16,
        "vcc_pin": 16,
        "gnd_pin": 8,
        "symbol_type": "ic_box",
        "output_type": "totem",
        "units": {
            "A": {
                "I0": _p(4, "in", "high", "left", "数据输入D0"),
                "I1": _p(3, "in", "high", "left", "数据输入D1"),
                "I2": _p(2, "in", "high", "left", "数据输入D2"),
                "I3": _p(1, "in", "high", "left", "数据输入D3"),
                "I4": _p(15, "in", "high", "left", "数据输入D4"),
                "I5": _p(14, "in", "high", "left", "数据输入D5"),
                "I6": _p(13, "in", "high", "left", "数据输入D6"),
                "I7": _p(12, "in", "high", "left", "数据输入D7"),
                "S0": _p(11, "in", "high", "bottom", "选择端S0(LSB)"),
                "S1": _p(10, "in", "high", "bottom", "选择端S1"),
                "S2": _p(9, "in", "high", "bottom", "选择端S2(MSB)"),
                "E_N": _p(7, "in", "low", "top", "使能端(低有效)"),
                "Y": _p(5, "out", "high", "right", "同相输出Y"),
                "Y_N": _p(6, "out", "low", "right", "互补输出W/Y'"),
            }
        },
        "function_summary": "8选1数据选择器，带互补输出Y/Y_N和低有效使能E_N，DIP-16",
        "gotchas": [
            "计数型序列发生器常用 74HC161 的 Q2,Q1,Q0 接 S2,S1,S0，注意S2=9(MSB)、S0=11(LSB)别接反",
            "I0~I3在左侧倒序(4,3,2,1)，I4~I7在右侧倒序(15,14,13,12)",
            "E_N(7脚)必须接GND才使能；E_N=1时强制 Y=0, Y_N=1",
        ],
    },
    "74HC153": {
        "name": "74HC153",
        "aliases": _std_74_aliases("153"),
        "category": "mux",
        "package_pins": 16,
        "vcc_pin": 16,
        "gnd_pin": 8,
        "symbol_type": "ic_box",
        "output_type": "totem",
        "units": {
            "A": {
                "E_N": _p(1, "in", "low", "top", "通道1使能(低有效)"),
                "I0": _p(6, "in", "high", "left", "通道1输入I0"),
                "I1": _p(5, "in", "high", "left", "通道1输入I1"),
                "I2": _p(4, "in", "high", "left", "通道1输入I2"),
                "I3": _p(3, "in", "high", "left", "通道1输入I3"),
                "S0": _p(14, "in", "high", "bottom", "公共选择S0(LSB)"),
                "S1": _p(2, "in", "high", "bottom", "公共选择S1(MSB)"),
                "Y": _p(7, "out", "high", "right", "通道1输出1Y"),
            },
            "B": {
                "E_N": _p(15, "in", "low", "top", "通道2使能(低有效)"),
                "I0": _p(10, "in", "high", "left", "通道2输入I0"),
                "I1": _p(11, "in", "high", "left", "通道2输入I1"),
                "I2": _p(12, "in", "high", "left", "通道2输入I2"),
                "I3": _p(13, "in", "high", "left", "通道2输入I3"),
                "S0": _p(14, "in", "high", "bottom", "公共选择S0(LSB)"),
                "S1": _p(2, "in", "high", "bottom", "公共选择S1(MSB)"),
                "Y": _p(9, "out", "high", "right", "通道2输出2Y"),
            },
        },
        "function_summary": "双4选1数据选择器，两组共用地址线S1(2脚)/S0(14脚)，DIP-16",
        "gotchas": [
            "S0(14脚)和S1(2脚)在芯片两对角，两组复用，接线时容易漏接或接反",
            "E_N=1时输出固定为0，不会高阻",
        ],
    },
    "74HC161": {
        "name": "74HC161",
        "aliases": _std_74_aliases("161"),
        "category": "counter",
        "package_pins": 16,
        "vcc_pin": 16,
        "gnd_pin": 8,
        "symbol_type": "ic_box",
        "output_type": "totem",
        "units": {
            "A": {
                "CLR_N": _p(1, "in", "low", "bottom", "异步清零(低有效)"),
                "CLK": _p(2, "in", "posedge", "left", "时钟CP(上升沿触发)"),
                "D0": _p(3, "in", "high", "left", "并行预置D0(LSB)"),
                "D1": _p(4, "in", "high", "left", "并行预置D1"),
                "D2": _p(5, "in", "high", "left", "并行预置D2"),
                "D3": _p(6, "in", "high", "left", "并行预置D3(MSB)"),
                "ENP": _p(7, "in", "high", "top", "并行计数使能P(高有效)"),
                "LD_N": _p(9, "in", "low", "top", "同步置数(低有效)"),
                "ENT": _p(10, "in", "high", "top", "串行/进位使能T(高有效)"),
                "Q0": _p(14, "out", "high", "right", "输出Q0(LSB)"),
                "Q1": _p(13, "out", "high", "right", "输出Q1"),
                "Q2": _p(12, "out", "high", "right", "输出Q2"),
                "Q3": _p(11, "out", "high", "right", "输出Q3(MSB)"),
                "RCO": _p(15, "out", "high", "right", "进位输出TC=Q3Q2Q1Q0·ENT"),
            }
        },
        "function_summary": "4位同步二进制加法计数器(异步清零CLR_N，同步置数LD_N)，DIP-16",
        "gotchas": [
            "CLR_N是异步清零(立即生效)，LD_N是同步置数(等下一个CLK上升沿生效！)",
            "做任意进制计数器时：反馈清零法译码目标态M(毛刺短)，反馈置数法译码M-1",
            "ENT(10脚)和ENP(7脚)必须都接VCC才能正常计数；RCO仅受ENT控制(不受ENP控制)",
        ],
    },
    "74HC191": {
        "name": "74HC191",
        "aliases": _std_74_aliases("191"),
        "category": "counter",
        "package_pins": 16,
        "vcc_pin": 16,
        "gnd_pin": 8,
        "symbol_type": "ic_box",
        "output_type": "totem",
        "units": {
            "A": {
                "D0": _p(15, "in", "high", "left", "预置输入A/D0(LSB)"),
                "D1": _p(1, "in", "high", "left", "预置输入B/D1"),
                "D2": _p(10, "in", "high", "left", "预置输入C/D2"),
                "D3": _p(9, "in", "high", "left", "预置输入D/D3(MSB)"),
                "CTEN_N": _p(4, "in", "low", "top", "计数使能(低有效)"),
                "D_U": _p(5, "in", "high", "top", "加/减控制(0=加,1=减)"),
                "LOAD_N": _p(11, "in", "low", "bottom", "异步置数(低有效)"),
                "CLK": _p(14, "in", "posedge", "left", "时钟CP(上升沿触发)"),
                "Q0": _p(3, "out", "high", "right", "输出QA/Q0(LSB)"),
                "Q1": _p(2, "out", "high", "right", "输出QB/Q1"),
                "Q2": _p(6, "out", "high", "right", "输出QC/Q2"),
                "Q3": _p(7, "out", "high", "right", "输出QD/Q3(MSB)"),
                "MAX_MIN": _p(12, "out", "high", "right", "极值输出TC/MAX_MIN"),
                "RCO_N": _p(13, "out", "low", "right", "行波时钟输出(低有效)"),
            }
        },
        "function_summary": "4位同步可逆二进制计数器(异步置数LOAD_N，D_U=0加/1减)，DIP-16",
        "gotchas": [
            "LOAD_N(11脚)是异步置数，与74HC161的同步置数LD_N完全不同！",
            "【模M计数关键陷阱】用异步LOAD_N做0~M-1加法计数时，必须译码目标态M(如模10译码10=1010、模6译码6=0110、模12译码12=1100)而非M-1，否则M-1瞬间被异步清零消失只数到M-2！",
            "提前异步置数回0时，RCO_N（加计数终值15、减计数终值0，且需CTEN_N=0与CLK=0才有效）不会触发，级联须改用译码脉冲/高位边沿或换用74HC161同步LD_N(译码M-1)",
            "CTEN_N(4脚)低电平才计数；D_U(5脚)=0为加法，D_U=1为减法",
            "RCO_N = !(MAX_MIN & !CTEN_N & !CLK)，级联时务必在CLK高电平期间切换D_U避免误触发",
        ],
    },
    "74HC194": {
        "name": "74HC194",
        "aliases": _std_74_aliases("194"),
        "category": "shift",
        "package_pins": 16,
        "vcc_pin": 16,
        "gnd_pin": 8,
        "symbol_type": "ic_box",
        "output_type": "totem",
        "units": {
            "A": {
                "CLR_N": _p(1, "in", "low", "bottom", "异步清零MR(低有效)"),
                "DSR": _p(2, "in", "high", "left", "右移串行输入(向Q3移动)"),
                "D0": _p(3, "in", "high", "left", "并行输入D0"),
                "D1": _p(4, "in", "high", "left", "并行输入D1"),
                "D2": _p(5, "in", "high", "left", "并行输入D2"),
                "D3": _p(6, "in", "high", "left", "并行输入D3"),
                "DSL": _p(7, "in", "high", "left", "左移串行输入(向Q0移动)"),
                "S0": _p(9, "in", "high", "top", "模式控制S0"),
                "S1": _p(10, "in", "high", "top", "模式控制S1"),
                "CLK": _p(11, "in", "posedge", "left", "时钟CP(上升沿触发)"),
                "Q0": _p(15, "out", "high", "right", "输出Q0"),
                "Q1": _p(14, "out", "high", "right", "输出Q1"),
                "Q2": _p(13, "out", "high", "right", "输出Q2"),
                "Q3": _p(12, "out", "high", "right", "输出Q3"),
            }
        },
        "function_summary": "4位双向通用移位寄存器(S1S0: 00保持, 01右移, 10左移, 11并置)，DIP-16",
        "gotchas": [
            "右移(S1=0,S0=1)时方向是 DSR->Q0->Q1->Q2->Q3；左移(S1=1,S0=0)是 Q0<-Q1<-Q2<-Q3<-DSL",
            "环形/扭环形计数器需通过外部反馈或初态预置避免全0锁死",
        ],
    },

    # ==================== User Extra Kit Chips (9) ====================
    "74HC01": _quad_2in_gate(
        name="74HC01",
        aliases=_std_74_aliases("01"),
        symbol_type="nand",
        output_type="open_drain",
        summary="四2输入开漏(OD)与非门，输出脚在1/4/10/13(与74HC03/74HC00引脚不同！)，DIP-14",
        gotchas=[
            "【严重易错】74HC01引脚是 1Y=1, 1A=2, 1B=3，与74HC00/74HC03的 1A=1, 1B=2, 1Y=3 完全不同！不可直接插替！",
            "开漏输出内部无上拉PMOS，输出高电平必须外接上拉电阻(典型4.7kΩ~10kΩ)到VCC",
            "多个开漏输出可以直接线与(wired-AND)接到同一条带上拉电阻的总线上",
        ],
        pin_order="7401",
    ),
    "74HC03": _quad_2in_gate(
        name="74HC03",
        aliases=_std_74_aliases("03"),
        symbol_type="nand",
        output_type="open_drain",
        summary="四2输入开漏(OD)与非门，引脚排布与74HC00完全一致(1A=1,1B=2,1Y=3)，DIP-14",
        gotchas=[
            "开漏输出必须外接上拉电阻到VCC才能输出高电平(否则拉低后只能浮空)",
            "引脚排布同74HC00，与74HC01不同；多个74HC03输出可安全线与",
        ],
        pin_order="7400",
    ),
    "74HC12": _triple_3in_nand(
        name="74HC12",
        aliases=_std_74_aliases("12"),
        output_type="open_drain",
        summary="三3输入开漏(OD)与非门，引脚排布与74HC10一致，DIP-14",
        gotchas=[
            "开漏输出必须外接上拉电阻(如4.7kΩ~10kΩ)到VCC才能得到高电平",
            "若当作2输入使用，多余输入端必须接VCC",
            "老式74LS12仅支持5V±5%，74HC12支持2V~6V",
        ],
    ),
    "74HC48": {
        "name": "74HC48",
        "aliases": _std_74_aliases("48", ["74LS48", "74LS48N"]),
        "category": "decoder",
        "package_pins": 16,
        "vcc_pin": 16,
        "gnd_pin": 8,
        "symbol_type": "ic_box",
        "output_type": "totem",
        "units": {
            "A": {
                "A": _p(7, "in", "high", "left", "BCD输入A(2^0, LSB)"),
                "B": _p(1, "in", "high", "left", "BCD输入B(2^1)"),
                "C": _p(2, "in", "high", "left", "BCD输入C(2^2)"),
                "D": _p(6, "in", "high", "left", "BCD输入D(2^3, MSB)"),
                "LT_N": _p(3, "in", "low", "top", "灯测试输入(低有效，全亮)"),
                "BI_RBO_N": _p(4, "inout", "low", "top", "消隐输入/动态灭零输出(低有效)"),
                "RBI_N": _p(5, "in", "low", "top", "动态灭零输入(低有效)"),
                "a": _p(13, "out", "high", "right", "段输出a(高有效)"),
                "b": _p(12, "out", "high", "right", "段输出b(高有效)"),
                "c": _p(11, "out", "high", "right", "段输出c(高有效)"),
                "d": _p(10, "out", "high", "right", "段输出d(高有效)"),
                "e": _p(9, "out", "high", "right", "段输出e(高有效)"),
                "f": _p(15, "out", "high", "right", "段输出f(高有效)"),
                "g": _p(14, "out", "high", "right", "段输出g(高有效)"),
            }
        },
        "function_summary": "BCD-七段共阴极数码管译码驱动器(高电平有效输出a~g)，DIP-16",
        "gotchas": [
            "只能配共阴极数码管(SEG7_CC，COM接GND)；若接共阳极请改用74HC47",
            "LT_N(3脚)、RBI_N(5脚)正常显示时接VCC；BI_RBO_N(4脚)为开漏双向脚，不用动态灭零时可悬空或经上拉/直连VCC",
            "BCD输入引脚不是顺序排列：A=7(LSB), B=1, C=2, D=6(MSB)",
            "74HC48/74LS48驱动LED数码管建议每段串联220Ω~470Ω限流电阻",
        ],
    },
    "74HC244": {
        "name": "74HC244",
        "aliases": _std_74_aliases("244"),
        "category": "buffer",
        "package_pins": 20,
        "vcc_pin": 20,
        "gnd_pin": 10,
        "symbol_type": "ic_box",
        "output_type": "tristate",
        "units": {
            "A": {
                "OE_N": _p(1, "in", "low", "top", "组1输出使能1OE_N(低有效)"),
                "A0": _p(2, "in", "high", "left", "1A0"),
                "A1": _p(4, "in", "high", "left", "1A1"),
                "A2": _p(6, "in", "high", "left", "1A2"),
                "A3": _p(8, "in", "high", "left", "1A3"),
                "Y0": _p(18, "out", "high", "right", "1Y0"),
                "Y1": _p(16, "out", "high", "right", "1Y1"),
                "Y2": _p(14, "out", "high", "right", "1Y2"),
                "Y3": _p(12, "out", "high", "right", "1Y3"),
            },
            "B": {
                "OE_N": _p(19, "in", "low", "top", "组2输出使能2OE_N(低有效)"),
                "A0": _p(17, "in", "high", "left", "2A0"),
                "A1": _p(15, "in", "high", "left", "2A1"),
                "A2": _p(13, "in", "high", "left", "2A2"),
                "A3": _p(11, "in", "high", "left", "2A3"),
                "Y0": _p(3, "out", "high", "right", "2Y0"),
                "Y1": _p(5, "out", "high", "right", "2Y1"),
                "Y2": _p(7, "out", "high", "right", "2Y2"),
                "Y3": _p(9, "out", "high", "right", "2Y3"),
            },
        },
        "function_summary": "八路(两组4位)同相三态总线缓冲器/线驱动器，DIP-20",
        "gotchas": [
            "DIP-20封装电源在20脚(VCC)和10脚(GND)，不要按14/16脚芯片习惯接线",
            "1A和2Y交错分布在芯片左侧(2,3,4,5,6,7,8,9)，面包板走线务必对照脚号",
            "两组的OE_N(1脚和19脚)都是低有效，不用时接VCC",
        ],
    },
    "74HC245": {
        "name": "74HC245",
        "aliases": _std_74_aliases("245"),
        "category": "buffer",
        "package_pins": 20,
        "vcc_pin": 20,
        "gnd_pin": 10,
        "symbol_type": "ic_box",
        "output_type": "tristate",
        "units": {
            "A": {
                "DIR": _p(1, "in", "high", "top", "方向控制(1: A->B, 0: B->A)"),
                "OE_N": _p(19, "in", "low", "top", "使能控制(低有效，1: 高阻隔离)"),
                "A0": _p(2, "inout", "high", "left", "A总线bit0"),
                "A1": _p(3, "inout", "high", "left", "A总线bit1"),
                "A2": _p(4, "inout", "high", "left", "A总线bit2"),
                "A3": _p(5, "inout", "high", "left", "A总线bit3"),
                "A4": _p(6, "inout", "high", "left", "A总线bit4"),
                "A5": _p(7, "inout", "high", "left", "A总线bit5"),
                "A6": _p(8, "inout", "high", "left", "A总线bit6"),
                "A7": _p(9, "inout", "high", "left", "A总线bit7"),
                "B0": _p(18, "inout", "high", "right", "B总线bit0"),
                "B1": _p(17, "inout", "high", "right", "B总线bit1"),
                "B2": _p(16, "inout", "high", "right", "B总线bit2"),
                "B3": _p(15, "inout", "high", "right", "B总线bit3"),
                "B4": _p(14, "inout", "high", "right", "B总线bit4"),
                "B5": _p(13, "inout", "high", "right", "B总线bit5"),
                "B6": _p(12, "inout", "high", "right", "B总线bit6"),
                "B7": _p(11, "inout", "high", "right", "B总线bit7"),
            }
        },
        "function_summary": "八位双向三态总线收发器 (DIR=1: A→B, DIR=0: B→A, OE_N=1: 隔离)，DIP-20",
        "gotchas": [
            "DIP-20封装：VCC=20脚，GND=10脚",
            "B0~B7从18脚递减到11脚，与A0~A7(2~9脚)一一正对，最方便直插布线",
            "方向控制DIR和OE_N同时驱动时，禁止把输出端和外部另一推挽源短接",
        ],
    },
    "74HC374": {
        "name": "74HC374",
        "aliases": _std_74_aliases("374"),
        "category": "ff",
        "package_pins": 20,
        "vcc_pin": 20,
        "gnd_pin": 10,
        "symbol_type": "ic_box",
        "output_type": "tristate",
        "units": {
            "A": {
                "OE_N": _p(1, "in", "low", "top", "输出使能(低有效)"),
                "CLK": _p(11, "in", "posedge", "bottom", "时钟CP(上升沿锁存)"),
                "D0": _p(3, "in", "high", "left", "数据输入D0"),
                "D1": _p(4, "in", "high", "left", "数据输入D1"),
                "D2": _p(7, "in", "high", "left", "数据输入D2"),
                "D3": _p(8, "in", "high", "left", "数据输入D3"),
                "D4": _p(13, "in", "high", "left", "数据输入D4"),
                "D5": _p(14, "in", "high", "left", "数据输入D5"),
                "D6": _p(17, "in", "high", "left", "数据输入D6"),
                "D7": _p(18, "in", "high", "left", "数据输入D7"),
                "Q0": _p(2, "out", "high", "right", "三态输出Q0"),
                "Q1": _p(5, "out", "high", "right", "三态输出Q1"),
                "Q2": _p(6, "out", "high", "right", "三态输出Q2"),
                "Q3": _p(9, "out", "high", "right", "三态输出Q3"),
                "Q4": _p(12, "out", "high", "right", "三态输出Q4"),
                "Q5": _p(15, "out", "high", "right", "三态输出Q5"),
                "Q6": _p(16, "out", "high", "right", "三态输出Q6"),
                "Q7": _p(19, "out", "high", "right", "三态输出Q7"),
            }
        },
        "function_summary": "八位上升沿D触发器/寄存器(三态输出，无清零端)，DIP-20",
        "gotchas": [
            "DIP-20封装：VCC=20脚，GND=10脚；11脚是CLK(上升沿)，与74HC573的LE电平透明完全不同",
            "D与Q交错排列，不如74HC574规整；上电初态不确定且无硬件CLR_N",
            "OE_N(1脚)只控制输出是否高阻，不影响内部触发器正常采样",
        ],
    },
    "74HC573": {
        "name": "74HC573",
        "aliases": _std_74_aliases("573"),
        "category": "latch",
        "package_pins": 20,
        "vcc_pin": 20,
        "gnd_pin": 10,
        "symbol_type": "ic_box",
        "output_type": "tristate",
        "units": {
            "A": {
                "OE_N": _p(1, "in", "low", "top", "输出使能(低有效)"),
                "LE": _p(11, "in", "high", "bottom", "锁存使能(高透明,下降沿锁存)"),
                "D0": _p(2, "in", "high", "left", "数据输入D0"),
                "D1": _p(3, "in", "high", "left", "数据输入D1"),
                "D2": _p(4, "in", "high", "left", "数据输入D2"),
                "D3": _p(5, "in", "high", "left", "数据输入D3"),
                "D4": _p(6, "in", "high", "left", "数据输入D4"),
                "D5": _p(7, "in", "high", "left", "数据输入D5"),
                "D6": _p(8, "in", "high", "left", "数据输入D6"),
                "D7": _p(9, "in", "high", "left", "数据输入D7"),
                "Q0": _p(19, "out", "high", "right", "三态输出Q0"),
                "Q1": _p(18, "out", "high", "right", "三态输出Q1"),
                "Q2": _p(17, "out", "high", "right", "三态输出Q2"),
                "Q3": _p(16, "out", "high", "right", "三态输出Q3"),
                "Q4": _p(15, "out", "high", "right", "三态输出Q4"),
                "Q5": _p(14, "out", "high", "right", "三态输出Q5"),
                "Q6": _p(13, "out", "high", "right", "三态输出Q6"),
                "Q7": _p(12, "out", "high", "right", "三态输出Q7"),
            }
        },
        "function_summary": "八位透明D锁存器(三态输出，LE=1直通/LE=0保持)，DIP-20",
        "gotchas": [
            "DIP-20封装：VCC=20脚，GND=10脚；D0~D7在左(2~9脚)，Q0~Q7在右(19~12脚)流线对齐",
            "LE是电平敏感的透明锁存(不同于74HC374的边沿触发)，LE=1期间输入变化会直通输出",
            "OE_N(1脚)接低才输出；OE_N=1高阻态但内部锁存值保留",
        ],
    },
    "CD4007": {
        "name": "CD4007",
        "aliases": ["4007", "CD4007UB", "CD4007UBE", "CD4007BE", "CD4007AE", "HEF4007", "MC14007"],
        "category": "mosfet",
        "package_pins": 14,
        "vcc_pin": 14,
        "gnd_pin": 7,
        "symbol_type": "mosfet_array",
        "output_type": "passive",
        "units": {
            "A": {
                "1G": _p(6, "in", "high", "left", "对1公共栅极(P1+N1)"),
                "1DP": _p(13, "inout", "high", "right", "对1 PMOS漏极(源极内接14脚VDD)"),
                "1DN": _p(8, "inout", "high", "right", "对1 NMOS漏极(源极内接7脚VSS)"),
            },
            "B": {
                "2G": _p(3, "in", "high", "left", "对2公共栅极(P2+N2)"),
                "2SP": _p(2, "inout", "high", "top", "对2 PMOS源极(需外接VDD)"),
                "2DP": _p(1, "inout", "high", "right", "对2 PMOS漏极"),
                "2SN": _p(4, "inout", "high", "bottom", "对2 NMOS源极(需外接VSS/GND)"),
                "2DN": _p(5, "inout", "high", "right", "对2 NMOS漏极"),
            },
            "C": {
                "3G": _p(10, "in", "high", "left", "反相器3公共栅极(P3+N3)"),
                "3SP": _p(11, "inout", "high", "top", "反相器3 PMOS源极(需外接VDD)"),
                "3SN": _p(9, "inout", "high", "bottom", "反相器3 NMOS源极(需外接VSS/GND)"),
                "3Y": _p(12, "inout", "high", "right", "反相器3公共漏极(P3+N3漏极内连，双向MOS端)"),
            },
        },
        "function_summary": "双互补对+反相器CMOS MOSFET阵列(3对PMOS/NMOS，衬底分别内接14/7脚)，DIP-14",
        "gotchas": [
            "【衬底铁律】所有PMOS衬底内接14脚(VDD)，所有NMOS衬底内接7脚(VSS)，必须接系统最高/最低电位防体二极管正偏闩锁",
            "对1的源极已内接电源(P1S=14, N1S=7)，外接13与8脚即可构成反相器；对2独立引出S/D",
            "第3组(9/10/11/12)的漏极已内连为12脚(3Y)，把11接VDD、9接GND即成独立反相器",
            "可搭自定义CMOS反相器、与非/或非门、传输门或模拟放大器，注意未用栅极不可悬空",
        ],
    },

    # ==================== Peripherals (6) ====================
    "LED": {
        "name": "LED",
        "aliases": ["DIODE_LED", "发光二极管", "灯"],
        "category": "peripheral",
        "package_pins": 2,
        "vcc_pin": None,
        "gnd_pin": None,
        "symbol_type": "led",
        "output_type": "passive",
        "units": {
            "A": {
                "A": _p(1, "passive", "high", "left", "阳极(长脚，正极)"),
                "K": _p(2, "passive", "low", "right", "阴极(短脚/平边，负极)"),
            }
        },
        "function_summary": "发光二极管(阳极A高、阴极K低导通发光，必须串220Ω~1kΩ限流电阻)",
        "gotchas": [
            "长脚为阳极(A)，短脚/外壳平边侧为阴极(K)",
            "禁止不串限流电阻直接挂5V或推挽输出，典型串220Ω~470Ω",
        ],
    },
    "RES": {
        "name": "RES",
        "aliases": ["R", "RESISTOR", "电阻", "限流电阻"],
        "category": "peripheral",
        "package_pins": 2,
        "vcc_pin": None,
        "gnd_pin": None,
        "symbol_type": "res",
        "output_type": "passive",
        "units": {
            "A": {
                "P1": _p(1, "passive", "none", "left", "电阻端1"),
                "P2": _p(2, "passive", "none", "right", "电阻端2"),
            }
        },
        "function_summary": "无极性电阻(限流/上拉/下拉)",
        "gotchas": [
            "LED限流常用220Ω~470Ω；开漏上拉常用4.7kΩ~10kΩ；按键下拉常用10kΩ",
        ],
    },
    "SEG7_CC": {
        "name": "SEG7_CC",
        "aliases": ["7SEG_CC", "SEG7", "CC_7SEG", "共阴数码管", "数码管共阴"],
        "category": "peripheral",
        "package_pins": 9,
        "vcc_pin": None,
        "gnd_pin": 9,
        "symbol_type": "seg7",
        "output_type": "passive",
        "units": {
            "A": {
                "a": _p(1, "in", "high", "left", "a段(高电平亮)"),
                "b": _p(2, "in", "high", "left", "b段(高电平亮)"),
                "c": _p(3, "in", "high", "left", "c段(高电平亮)"),
                "d": _p(4, "in", "high", "left", "d段(高电平亮)"),
                "e": _p(5, "in", "high", "left", "e段(高电平亮)"),
                "f": _p(6, "in", "high", "left", "f段(高电平亮)"),
                "g": _p(7, "in", "high", "left", "g段(高电平亮)"),
                "dp": _p(8, "in", "high", "left", "小数点dp(高电平亮)"),
                "COM": _p(9, "gnd", "low", "bottom", "公共阴极(接GND)"),
            }
        },
        "function_summary": "共阴极七段数码管(COM接GND，段输入高电平点亮，配74HC48)",
        "gotchas": [
            "与74HC48搭配使用，COM必须接GND；每段建议串联220Ω~470Ω限流电阻",
            "实物DIP-10封装通常是3/8脚为公共端，本符号采用逻辑脚号1~9",
        ],
    },
    "SEG7_CA": {
        "name": "SEG7_CA",
        "aliases": ["7SEG_CA", "CA_7SEG", "共阳数码管", "数码管共阳"],
        "category": "peripheral",
        "package_pins": 9,
        "vcc_pin": 9,
        "gnd_pin": None,
        "symbol_type": "seg7",
        "output_type": "passive",
        "units": {
            "A": {
                "a": _p(1, "in", "low", "left", "a段(低电平亮)"),
                "b": _p(2, "in", "low", "left", "b段(低电平亮)"),
                "c": _p(3, "in", "low", "left", "c段(低电平亮)"),
                "d": _p(4, "in", "low", "left", "d段(低电平亮)"),
                "e": _p(5, "in", "low", "left", "e段(低电平亮)"),
                "f": _p(6, "in", "low", "left", "f段(低电平亮)"),
                "g": _p(7, "in", "low", "left", "g段(低电平亮)"),
                "dp": _p(8, "in", "low", "left", "小数点dp(低电平亮)"),
                "COM": _p(9, "pwr", "high", "top", "公共阳极(接VCC)"),
            }
        },
        "function_summary": "共阳极七段数码管(COM接VCC，段输入低电平点亮，配74HC47)",
        "gotchas": [
            "COM必须接VCC，段信号低电平亮；不要与74HC48直连(极性相反)",
            "每段建议串联220Ω~470Ω限流电阻",
        ],
    },
    "SW": {
        "name": "SW",
        "aliases": ["SWITCH", "KEY", "BTN", "BUTTON", "开关", "按键"],
        "category": "peripheral",
        "package_pins": 2,
        "vcc_pin": None,
        "gnd_pin": None,
        "symbol_type": "sw",
        "output_type": "passive",
        "units": {
            "A": {
                "OUT": _p(1, "out", "high", "right", "开关/按键输出端"),
            }
        },
        "function_summary": "拨码开关/按键输入元件(输出接入逻辑网络)",
        "gotchas": [
            "机械按键存在抖动，做时钟输入时必须经过RS触发器(如74HC00交叉耦合)消抖",
        ],
    },
    "PULLUP": {
        "name": "PULLUP",
        "aliases": ["PULL_UP", "R_PU", "上拉", "上拉电阻"],
        "category": "peripheral",
        "package_pins": 2,
        "vcc_pin": None,
        "gnd_pin": None,
        "symbol_type": "pullup",
        "output_type": "passive",
        "units": {
            "A": {
                "OUT": _p(1, "passive", "high", "bottom", "上拉至VCC端(典型4.7kΩ~10kΩ)"),
            }
        },
        "function_summary": "VCC上拉电阻快捷元件(用于74HC01/03/12开漏输出及总线弱上拉)",
        "gotchas": [
            "开漏输出(74HC01/03/12)必须挂载上拉电阻到VCC才能输出逻辑1",
        ],
    },
}

# ---------------------------------------------------------------------------
# Pin alias resolution tables (chip-specific + generic)
# ---------------------------------------------------------------------------
_GENERIC_PIN_ALIASES: dict[str, str] = {
    "SET_N": "PRE_N",
    "SD_N": "PRE_N",
    "/SD": "PRE_N",
    "/PRE": "PRE_N",
    "PRE": "PRE_N",
    "SET": "PRE_N",
    "NPRE": "PRE_N",
    "~PRE": "PRE_N",
    "RD_N": "CLR_N",
    "MR_N": "CLR_N",
    "/MR": "CLR_N",
    "/CLR": "CLR_N",
    "/RD": "CLR_N",
    "MR": "CLR_N",
    "CLR": "CLR_N",
    "RST_N": "CLR_N",
    "NCLR": "CLR_N",
    "~CLR": "CLR_N",
    "CP": "CLK",
    "CK": "CLK",
    "CLOCK": "CLK",
    "QN": "Q_N",
    "/Q": "Q_N",
    "~Q": "Q_N",
    "QBAR": "Q_N",
    "Q_BAR": "Q_N",
    "Q'": "Q_N",
    "/OE": "OE_N",
    "~OE": "OE_N",
    "NOE": "OE_N",
    "OE_BAR": "OE_N",
    "G_N": "E_N",
    "/E": "E_N",
    "/G": "E_N",
    "E": "E_N",
    "P1": "P1",
    "P2": "P2",
}

_CHIP_PIN_ALIASES: dict[str, dict[str, str]] = {
    "74HC161": {
        "A": "D0", "B": "D1", "C": "D2", "D": "D3",
        "P0": "D0", "P1": "D1", "P2": "D2", "P3": "D3",
        "QA": "Q0", "QB": "Q1", "QC": "Q2", "QD": "Q3",
        "P": "ENP", "CEP": "ENP",
        "T": "ENT", "CET": "ENT",
        "PE_N": "LD_N", "/PE": "LD_N", "PE": "LD_N", "LOAD_N": "LD_N", "/LOAD": "LD_N", "/LD": "LD_N", "LD": "LD_N",
        "MR_N": "CLR_N", "/MR": "CLR_N", "MR": "CLR_N", "CR_N": "CLR_N", "/CR": "CLR_N",
        "TC": "RCO", "CO": "RCO",
    },
    "74HC191": {
        "A": "D0", "B": "D1", "C": "D2", "D": "D3",
        "QA": "Q0", "QB": "Q1", "QC": "Q2", "QD": "Q3",
        "CTEN": "CTEN_N", "/CTEN": "CTEN_N", "CE_N": "CTEN_N",
        "DU": "D_U", "D/U": "D_U", "U_D": "D_U", "U/D": "D_U", "UP_DN": "D_U",
        "PL_N": "LOAD_N", "/PL": "LOAD_N", "PL": "LOAD_N", "LD_N": "LOAD_N", "/LOAD": "LOAD_N", "LOAD": "LOAD_N",
        "TC": "MAX_MIN", "MAX/MIN": "MAX_MIN", "MX_MN": "MAX_MIN",
        "RC_N": "RCO_N", "/RC": "RCO_N", "RC": "RCO_N", "/RCO": "RCO_N", "RCO": "RCO_N",
    },
    "74HC194": {
        "MR_N": "CLR_N", "/MR": "CLR_N", "MR": "CLR_N",
        "SR": "DSR", "DS_R": "DSR",
        "SL": "DSL", "DS_L": "DSL",
        "QA": "Q0", "QB": "Q1", "QC": "Q2", "QD": "Q3",
        "A": "D0", "B": "D1", "C": "D2", "D": "D3",
    },
    "74HC138": {
        "A0": "A", "A1": "B", "A2": "C",
        "/G2A": "G2A_N", "G2A": "G2A_N", "E1_N": "G2A_N",
        "/G2B": "G2B_N", "G2B": "G2B_N", "E2_N": "G2B_N",
        "E3": "G1",
        "Y0": "Y0_N", "Y1": "Y1_N", "Y2": "Y2_N", "Y3": "Y3_N",
        "Y4": "Y4_N", "Y5": "Y5_N", "Y6": "Y6_N", "Y7": "Y7_N",
        "/Y0": "Y0_N", "/Y1": "Y1_N", "/Y2": "Y2_N", "/Y3": "Y3_N",
        "/Y4": "Y4_N", "/Y5": "Y5_N", "/Y6": "Y6_N", "/Y7": "Y7_N",
    },
    "74HC151": {
        "D0": "I0", "D1": "I1", "D2": "I2", "D3": "I3",
        "D4": "I4", "D5": "I5", "D6": "I6", "D7": "I7",
        "A": "S0", "B": "S1", "C": "S2",
        "A0": "S0", "A1": "S1", "A2": "S2",
        "W": "Y_N", "W_N": "Y_N", "/W": "Y_N", "/Y": "Y_N", "WN": "Y_N", "YN": "Y_N",
        "G_N": "E_N", "/G": "E_N", "S_N": "E_N", "ST_N": "E_N", "EN_N": "E_N",
    },
    "74HC153": {
        "G_N": "E_N", "/G": "E_N", "ST_N": "E_N",
        "A": "S0", "B": "S1", "A0": "S0", "A1": "S1",
    },
    "74HC48": {
        "A0": "A", "A1": "B", "A2": "C", "A3": "D",
        "D0": "A", "D1": "B", "D2": "C", "D3": "D",
        "LT": "LT_N", "/LT": "LT_N",
        "BI_N": "BI_RBO_N", "RBO_N": "BI_RBO_N", "BI": "BI_RBO_N", "RBO": "BI_RBO_N", "BI/RBO": "BI_RBO_N", "/BI": "BI_RBO_N",
        "RBI": "RBI_N", "/RBI": "RBI_N",
        "QA": "a", "QB": "b", "QC": "c", "QD": "d", "QE": "e", "QF": "f", "QG": "g",
    },
    "74HC126": {
        "G": "OE", "EN": "OE",
    },
    "74HC244": {},
    "74HC245": {
        "T/R": "DIR", "T_R": "DIR", "G_N": "OE_N", "/G": "OE_N",
    },
    "74HC374": {
        "OC_N": "OE_N", "/OC": "OE_N", "CP": "CLK", "C": "CLK",
        "1D": "D0", "2D": "D1", "3D": "D2", "4D": "D3",
        "5D": "D4", "6D": "D5", "7D": "D6", "8D": "D7",
        "1Q": "Q0", "2Q": "Q1", "3Q": "Q2", "4Q": "Q3",
        "5Q": "Q4", "6Q": "Q5", "7Q": "Q6", "8Q": "Q7",
    },
    "74HC573": {
        "OC_N": "OE_N", "/OC": "OE_N", "C": "LE", "G": "LE", "EN": "LE",
        "1D": "D0", "2D": "D1", "3D": "D2", "4D": "D3",
        "5D": "D4", "6D": "D5", "7D": "D6", "8D": "D7",
        "1Q": "Q0", "2Q": "Q1", "3Q": "Q2", "4Q": "Q3",
        "5Q": "Q4", "6Q": "Q5", "7Q": "Q6", "8Q": "Q7",
    },
    "CD4007": {
        "1A": "1G", "G1": "1G",
        "D1P": "1DP", "P1D": "1DP",
        "D1N": "1DN", "N1D": "1DN",
        "2A": "2G", "G2": "2G",
        "S2P": "2SP", "P2S": "2SP",
        "D2P": "2DP", "P2D": "2DP",
        "S2N": "2SN", "N2S": "2SN",
        "D2N": "2DN", "N2D": "2DN",
        "3A": "3G", "G3": "3G",
        "S3P": "3SP", "P3S": "3SP",
        "S3N": "3SN", "N3S": "3SN",
        "3D": "3Y", "3DP": "3Y", "3DN": "3Y", "D3P": "3Y", "D3N": "3Y",
    },
}

# Build fast alias index (uppercased)
_ALIAS_MAP: dict[str, str] = {}
for _cname, _cdata in CHIPS.items():
    _ALIAS_MAP[_cname.upper()] = _cname
    for _al in _cdata.get("aliases", []):
        _ALIAS_MAP[_al.upper()] = _cname

_UNIT_ID_RE = re.compile(r"^([A-Za-z]+\d+)([A-Fa-f])$")


def split_comp_id(comp_id: str) -> tuple[str, str]:
    """Split 'U1A' -> ('U1', 'A'), 'U2' -> ('U2', '')."""
    s = (comp_id or "").strip()
    m = _UNIT_ID_RE.match(s)
    if m:
        return m.group(1), m.group(2).upper()
    return s, ""


def _all_chips_merged() -> dict[str, dict[str, Any]]:
    """Return built-in CHIPS merged with any user-defined custom chips (runtime overlay)."""
    merged: dict[str, dict[str, Any]] = dict(CHIPS)
    for cname, cdata in user_store.load_custom_chips().items():
        if cname.upper() not in {k.upper() for k in CHIPS}:
            merged[cname] = cdata
    return merged


def _build_alias_map(all_chips: dict[str, dict[str, Any]]) -> dict[str, str]:
    amap = dict(_ALIAS_MAP)
    for cname, cdata in all_chips.items():
        if cname in CHIPS:
            continue
        amap[cname.upper()] = cname
        for al in cdata.get("aliases", []):
            au = str(al).upper()
            if au not in amap:
                amap[au] = cname
    return amap


def get_chip(name: str) -> dict[str, Any] | None:
    """Return a deep copy of the chip definition by canonical name or alias (incl. custom chips)."""
    if not isinstance(name, str):
        return None
    all_chips = _all_chips_merged()
    amap = _build_alias_map(all_chips)
    key = name.strip().upper()
    canon = amap.get(key)
    if canon is None:
        cleaned = re.sub(r"[\s\-_]+", "", key)
        canon = amap.get(cleaned)
    if canon is None:
        return None
    chip = copy.deepcopy(all_chips[canon])
    chip["learned_notes"] = user_store.get_approved_notes_for_chip(canon)
    return chip


def list_chips(category: str | None = None) -> list[dict[str, Any]]:
    """List built-in + custom chips (optionally filtered by category)."""
    out = []
    cat_filter = category.strip().lower() if category else None
    all_chips = _all_chips_merged()
    for cname, data in all_chips.items():
        if cat_filter and str(data.get("category", "")).lower() != cat_filter:
            continue
        item = copy.deepcopy(data)
        item["learned_notes"] = user_store.get_approved_notes_for_chip(cname)
        out.append(item)
    return out


_CN_KEYWORDS: dict[str, list[str]] = {
    "与非": ["nand"],
    "与门": ["74HC08"],
    "或门": ["74HC32"],
    "异或": ["74HC86", "xor"],
    "反相": ["74HC04", "CD4007", "not"],
    "非门": ["74HC04"],
    "开漏": ["open_drain"],
    "oc": ["open_drain"],
    "od": ["open_drain"],
    "线与": ["open_drain"],
    "三态": ["tristate"],
    "缓冲": ["buffer"],
    "收发": ["74HC245"],
    "触发器": ["ff"],
    "锁存": ["latch"],
    "译码": ["decoder"],
    "选择器": ["mux"],
    "多路": ["mux"],
    "计数": ["counter"],
    "可逆": ["74HC191"],
    "移位": ["shift"],
    "数码管": ["74HC48", "SEG7_CC", "SEG7_CA"],
    "共阴": ["74HC48", "SEG7_CC"],
    "共阳": ["SEG7_CA"],
    "mos": ["mosfet", "CD4007"],
    "二极管": ["LED"],
    "电阻": ["RES", "PULLUP"],
    "上拉": ["PULLUP", "open_drain"],
    "开关": ["SW"],
    "按键": ["SW"],
}


def lookup_chip(query: str) -> list[dict[str, Any]]:
    """Search chips by exact name, alias, category, description, or Chinese keyword."""
    if not isinstance(query, str) or not query.strip():
        return list_chips()

    q = query.strip()
    exact = get_chip(q)
    if exact is not None:
        return [exact]

    ql = q.lower()
    qu = q.upper()
    hints: set[str] = set()
    for kw, targets in _CN_KEYWORDS.items():
        if kw in ql:
            hints.update(t.lower() for t in targets)

    scored: list[tuple[int, dict[str, Any]]] = []
    for cname, data in _all_chips_merged().items():
        score = 0
        if qu in cname.upper():
            score += 10
        if any(qu in al.upper() for al in data["aliases"]):
            score += 6
        if ql == data["category"].lower() or ql in data["category"].lower():
            score += 5
        if ql in data["function_summary"].lower():
            score += 4
        if ql in data["output_type"].lower():
            score += 4
        if any(ql in g.lower() for g in data["gotchas"]):
            score += 2
        # Hint boost
        if cname.lower() in hints:
            score += 7
        if data["symbol_type"].lower() in hints:
            score += 5
        if data["output_type"].lower() in hints:
            score += 5
        if data["category"].lower() in hints:
            score += 5
        if score > 0:
            item = copy.deepcopy(data)
            item["learned_notes"] = user_store.get_approved_notes_for_chip(cname)
            scored.append((score, item))

    scored.sort(key=lambda item: (-item[0], item[1]["name"]))
    return [item[1] for item in scored]


# Group-qualified pin aliases: chip -> {alias_upper: (required_unit, canonical_pin)}
_GROUP_QUALIFIED_ALIASES: dict[str, dict[str, tuple[str, str]]] = {
    "74HC244": {
        "1OE_N": ("A", "OE_N"), "1G_N": ("A", "OE_N"), "/1OE": ("A", "OE_N"), "/1G": ("A", "OE_N"),
        "2OE_N": ("B", "OE_N"), "2G_N": ("B", "OE_N"), "/2OE": ("B", "OE_N"), "/2G": ("B", "OE_N"),
        **{f"1A{i}": ("A", f"A{i}") for i in range(4)},
        **{f"1Y{i}": ("A", f"Y{i}") for i in range(4)},
        **{f"2A{i}": ("B", f"A{i}") for i in range(4)},
        **{f"2Y{i}": ("B", f"Y{i}") for i in range(4)},
    },
    "74HC153": {
        "1E_N": ("A", "E_N"), "/1E": ("A", "E_N"), "1G_N": ("A", "E_N"), "/1G": ("A", "E_N"), "1ST_N": ("A", "E_N"),
        "2E_N": ("B", "E_N"), "/2E": ("B", "E_N"), "2G_N": ("B", "E_N"), "/2G": ("B", "E_N"), "2ST_N": ("B", "E_N"),
        **{f"1I{i}": ("A", f"I{i}") for i in range(4)},
        **{f"1C{i}": ("A", f"I{i}") for i in range(4)},
        **{f"2I{i}": ("B", f"I{i}") for i in range(4)},
        **{f"2C{i}": ("B", f"I{i}") for i in range(4)},
        "1Y": ("A", "Y"),
        "2Y": ("B", "Y"),
    },
    "74HC125": {
        **{f"{idx+1}OE_N": (u, "OE_N") for idx, u in enumerate(("A", "B", "C", "D"))},
        **{f"/{idx+1}OE": (u, "OE_N") for idx, u in enumerate(("A", "B", "C", "D"))},
        **{f"{idx+1}A": (u, "A") for idx, u in enumerate(("A", "B", "C", "D"))},
        **{f"{idx+1}Y": (u, "Y") for idx, u in enumerate(("A", "B", "C", "D"))},
    },
    "74HC126": {
        **{f"{idx+1}OE": (u, "OE") for idx, u in enumerate(("A", "B", "C", "D"))},
        **{f"{idx+1}A": (u, "A") for idx, u in enumerate(("A", "B", "C", "D"))},
        **{f"{idx+1}Y": (u, "Y") for idx, u in enumerate(("A", "B", "C", "D"))},
    },
    "74HC74": {
        "1CLR_N": ("A", "CLR_N"), "1CLR": ("A", "CLR_N"), "1RD_N": ("A", "CLR_N"), "/1CLR": ("A", "CLR_N"),
        "1PRE_N": ("A", "PRE_N"), "1PRE": ("A", "PRE_N"), "1SD_N": ("A", "PRE_N"), "1SET": ("A", "PRE_N"), "/1PRE": ("A", "PRE_N"),
        "1D": ("A", "D"), "1CLK": ("A", "CLK"), "1CP": ("A", "CLK"), "1Q": ("A", "Q"), "1Q_N": ("A", "Q_N"), "1QN": ("A", "Q_N"), "/1Q": ("A", "Q_N"),
        "2CLR_N": ("B", "CLR_N"), "2CLR": ("B", "CLR_N"), "2RD_N": ("B", "CLR_N"), "/2CLR": ("B", "CLR_N"),
        "2PRE_N": ("B", "PRE_N"), "2PRE": ("B", "PRE_N"), "2SD_N": ("B", "PRE_N"), "2SET": ("B", "PRE_N"), "/2PRE": ("B", "PRE_N"),
        "2D": ("B", "D"), "2CLK": ("B", "CLK"), "2CP": ("B", "CLK"), "2Q": ("B", "Q"), "2Q_N": ("B", "Q_N"), "2QN": ("B", "Q_N"), "/2Q": ("B", "Q_N"),
    },
    "74HC00": {
        **{f"{idx+1}{p}": (u, p) for idx, u in enumerate(("A", "B", "C", "D")) for p in ("A", "B", "Y")},
    },
    "74HC01": {
        **{f"{idx+1}{p}": (u, p) for idx, u in enumerate(("A", "B", "C", "D")) for p in ("A", "B", "Y")},
    },
    "74HC03": {
        **{f"{idx+1}{p}": (u, p) for idx, u in enumerate(("A", "B", "C", "D")) for p in ("A", "B", "Y")},
    },
    "74HC08": {
        **{f"{idx+1}{p}": (u, p) for idx, u in enumerate(("A", "B", "C", "D")) for p in ("A", "B", "Y")},
    },
    "74HC32": {
        **{f"{idx+1}{p}": (u, p) for idx, u in enumerate(("A", "B", "C", "D")) for p in ("A", "B", "Y")},
    },
    "74HC86": {
        **{f"{idx+1}{p}": (u, p) for idx, u in enumerate(("A", "B", "C", "D")) for p in ("A", "B", "Y")},
    },
    "74HC04": {
        **{f"{idx+1}{p}": (u, p) for idx, u in enumerate(("A", "B", "C", "D", "E", "F")) for p in ("A", "Y")},
    },
    "74HC10": {
        **{f"{idx+1}{p}": (u, p) for idx, u in enumerate(("A", "B", "C")) for p in ("A", "B", "C", "Y")},
    },
    "74HC12": {
        **{f"{idx+1}{p}": (u, p) for idx, u in enumerate(("A", "B", "C")) for p in ("A", "B", "C", "Y")},
    },
    "74HC20": {
        **{f"{idx+1}{p}": (u, p) for idx, u in enumerate(("A", "B")) for p in ("A", "B", "C", "D", "Y")},
    },
}


def resolve_pin_error_hint(comp: dict[str, Any], pin_name: str) -> str:
    """Return a concise diagnostic hint when resolve_pin() rejects a pin reference."""
    if not isinstance(comp, dict) or not isinstance(pin_name, str):
        return ""
    chip = get_chip(comp.get("chip", ""))
    if chip is None:
        return ""
    cname = chip["name"]
    units = chip["units"]
    unit = (comp.get("unit") or "").strip().upper()
    if not unit:
        _, inferred = split_comp_id(comp.get("id", ""))
        unit = inferred if inferred in units else next(iter(units.keys()))
    p_raw = pin_name.strip()
    p_upper = p_raw.upper()

    if cname == "74HC126" and p_upper in ("OE_N", "/OE", "~OE", "NOE", "OE_BAR"):
        return "74HC126 使能端为高电平有效 OE（不是低有效 OE_N，与 74HC125 极性相反）"
    if cname == "74HC125" and p_upper == "OE":
        return "74HC125 使能端为低电平有效 OE_N（不是高有效 OE，与 74HC126 极性相反）"

    gq = _GROUP_QUALIFIED_ALIASES.get(cname, {})
    if p_upper in gq:
        req_unit, canon_pin = gq[p_upper]
        if req_unit != unit:
            return f"分组引脚别名 '{p_raw}' 属于单元 {req_unit} ({canon_pin})，与当前单元 {unit} 不匹配"

    if p_raw.isdigit():
        pnum = int(p_raw)
        for uid, upins in units.items():
            for pname, info in upins.items():
                if info["pin"] == pnum and uid != unit:
                    return f"物理引脚 {pnum} 属于 {cname} 单元 {uid} ({pname})，不属于当前单元 {unit}"
    return ""


def resolve_pin(comp: dict[str, Any], pin_name: str) -> dict[str, Any] | None:
    """Resolve a component's pin name strictly preserving physical unit & pin identity.

    Returns dict:
        {"chip", "unit", "pin_name", "pin", "dir", "active", "side", "desc"}
    or None if invalid / mismatched unit / forbidden alias.
    """
    if not isinstance(comp, dict) or not isinstance(pin_name, str):
        return None
    chip_name_raw = comp.get("chip", "")
    chip = get_chip(chip_name_raw)
    if chip is None:
        return None

    cname = chip["name"]
    units = chip["units"]
    unit = (comp.get("unit") or "").strip().upper()
    if not unit:
        _, inferred = split_comp_id(comp.get("id", ""))
        unit = inferred if inferred in units else next(iter(units.keys()))

    p_raw = pin_name.strip()
    p_upper = p_raw.upper()

    # Check chip supply pins explicitly (e.g. U1.VCC / U1.GND / U1.VDD / U1.VSS)
    if p_upper in ("VCC", "VDD") and chip["vcc_pin"] is not None:
        return {
            "chip": cname,
            "unit": unit,
            "pin_name": "VCC",
            "pin": chip["vcc_pin"],
            "dir": "pwr",
            "active": "high",
            "side": "top",
            "desc": "正电源VCC/VDD",
        }
    if p_upper in ("GND", "VSS") and chip["gnd_pin"] is not None:
        return {
            "chip": cname,
            "unit": unit,
            "pin_name": "GND",
            "pin": chip["gnd_pin"],
            "dir": "gnd",
            "active": "low",
            "side": "bottom",
            "desc": "地GND/VSS",
        }

    # Numeric physical pin lookup: check supply pins first, then ONLY the selected unit
    if p_raw.isdigit():
        phys_pin_num = int(p_raw)
        if chip["vcc_pin"] is not None and phys_pin_num == chip["vcc_pin"]:
            return {
                "chip": cname,
                "unit": unit,
                "pin_name": "VCC",
                "pin": chip["vcc_pin"],
                "dir": "pwr",
                "active": "high",
                "side": "top",
                "desc": "正电源VCC/VDD",
            }
        if chip["gnd_pin"] is not None and phys_pin_num == chip["gnd_pin"]:
            return {
                "chip": cname,
                "unit": unit,
                "pin_name": "GND",
                "pin": chip["gnd_pin"],
                "dir": "gnd",
                "active": "low",
                "side": "bottom",
                "desc": "地GND/VSS",
            }
        upins = units.get(unit)
        if upins:
            for k, info in upins.items():
                if info["pin"] == phys_pin_num:
                    return {"chip": cname, "unit": unit, "pin_name": k, **info}
        return None

    # Enforce group-qualified aliases (must match the selected unit)
    gq = _GROUP_QUALIFIED_ALIASES.get(cname, {})
    if p_upper in gq:
        req_unit, canon_pin = gq[p_upper]
        if req_unit != unit:
            return None
        upins = units.get(req_unit, {})
        if canon_pin in upins:
            return {"chip": cname, "unit": req_unit, "pin_name": canon_pin, **upins[canon_pin]}
        return None

    # Build candidate pin names
    candidates = [p_raw, p_upper, p_raw.lower()]
    chip_alias = _CHIP_PIN_ALIASES.get(cname, {})
    if p_upper in chip_alias:
        candidates.append(chip_alias[p_upper])
    if p_upper in _GENERIC_PIN_ALIASES:
        candidates.append(_GENERIC_PIN_ALIASES[p_upper])

    def _find_in_unit(uid: str) -> dict[str, Any] | None:
        upins = units.get(uid)
        if not upins:
            return None
        lower_map = {k.lower(): k for k in upins}
        for cand in candidates:
            if cand in upins:
                info = upins[cand]
                return {"chip": cname, "unit": uid, "pin_name": cand, **info}
            if cand.lower() in lower_map:
                actual = lower_map[cand.lower()]
                info = upins[actual]
                return {"chip": cname, "unit": uid, "pin_name": actual, **info}
        return None

    # Preferred unit first
    hit = _find_in_unit(unit)
    if hit is not None:
        return hit

    # Named fallback ONLY for globally unique pin names across all units (e.g. CD4007 2G/3Y)
    matches: list[dict[str, Any]] = []
    for uid in units:
        if uid == unit:
            continue
        m = _find_in_unit(uid)
        if m is not None:
            matches.append(m)
    if len(matches) == 1:
        # Ensure the pin name itself does not exist in `unit` and is unique across the package
        return matches[0]

    return None


def normalize_netlist(netlist: dict[str, Any]) -> dict[str, Any]:
    """Return a normalized copy of a netlist matching the shared JSON contract."""
    if not isinstance(netlist, dict):
        raise ValueError("netlist must be a dict")

    title = str(netlist.get("title") or "未命名数字电路").strip()
    description = str(netlist.get("description") or "").strip()

    raw_comps = netlist.get("components") or []
    comps: list[dict[str, Any]] = []
    comp_map: dict[str, dict[str, Any]] = {}

    for rc in raw_comps:
        if not isinstance(rc, dict):
            continue
        cid = str(rc.get("id") or "").strip()
        chip_raw = str(rc.get("chip") or "").strip()
        chip = get_chip(chip_raw)
        canon_chip = chip["name"] if chip else chip_raw
        unit_raw = str(rc.get("unit") or "").strip().upper()
        if not unit_raw:
            _, inferred = split_comp_id(cid)
            if chip and inferred in chip["units"]:
                unit_raw = inferred
            elif chip:
                unit_raw = next(iter(chip["units"].keys()))
            else:
                unit_raw = "A"
        norm_c = {
            "id": cid,
            "chip": canon_chip,
            "unit": unit_raw,
            "label": str(rc.get("label") or "").strip(),
            "value": str(rc.get("value") or "").strip(),
        }
        comps.append(norm_c)
        if cid and cid not in comp_map:
            comp_map[cid] = norm_c

    raw_inputs = netlist.get("inputs") or []
    inputs: list[dict[str, Any]] = []
    input_names: set[str] = set()
    for ri in raw_inputs:
        if isinstance(ri, str):
            nm = ri.strip()
            inputs.append({"name": nm, "kind": "signal", "default": 0})
            input_names.add(nm)
        elif isinstance(ri, dict):
            nm = str(ri.get("name") or "").strip()
            kind = str(ri.get("kind") or "signal").strip().lower()
            if kind not in ("clock", "reset_n", "reset", "signal"):
                kind = "signal"
            default = 1 if ri.get("default") in (1, True, "1") else 0
            inputs.append({"name": nm, "kind": kind, "default": default})
            if nm:
                input_names.add(nm)

    raw_outputs = netlist.get("outputs") or []
    outputs: list[dict[str, Any]] = []
    for ro in raw_outputs:
        if isinstance(ro, str):
            nm = ro.strip()
            outputs.append({"name": nm, "net": nm})
        elif isinstance(ro, dict):
            nm = str(ro.get("name") or "").strip()
            net = str(ro.get("net") or nm).strip()
            outputs.append({"name": nm, "net": net})

    raw_nets = netlist.get("nets") or []
    nets: list[dict[str, Any]] = []
    for rn in raw_nets:
        if not isinstance(rn, dict):
            continue
        nname = str(rn.get("name") or "").strip()
        pwr_n = normalize_power_name(nname)
        if pwr_n is not None:
            nname = pwr_n
        nodes: list[str] = []
        seen: set[str] = set()
        for nd in rn.get("nodes") or []:
            s = str(nd).strip()
            if not s:
                continue
            pwr = normalize_power_name(s)
            if pwr is not None:
                norm_nd = pwr
            elif "." in s and s not in input_names:
                cid, pname = s.split(".", 1)
                cid = cid.strip()
                pname = pname.strip()
                cobj = comp_map.get(cid)
                if cobj:
                    resolved = resolve_pin(cobj, pname)
                    if resolved is not None:
                        # Invariant: normalization must never change physical package/pin identity
                        check_back = resolve_pin(cobj, resolved["pin_name"])
                        if (
                            check_back is not None
                            and check_back["pin"] == resolved["pin"]
                            and check_back["unit"] == resolved["unit"]
                        ):
                            norm_nd = f"{cid}.{resolved['pin_name']}"
                        else:
                            norm_nd = f"{cid}.{pname}"
                    else:
                        norm_nd = f"{cid}.{pname}"
                else:
                    norm_nd = f"{cid}.{pname}"
            else:
                norm_nd = s
            if norm_nd not in seen:
                seen.add(norm_nd)
                nodes.append(norm_nd)
        nets.append({"name": nname, "nodes": nodes})

    return {
        "title": title,
        "description": description,
        "components": comps,
        "inputs": inputs,
        "outputs": outputs,
        "nets": nets,
    }


__all__ = [
    "CHIPS",
    "VCC_ALIASES",
    "GND_ALIASES",
    "normalize_power_name",
    "split_comp_id",
    "get_chip",
    "list_chips",
    "lookup_chip",
    "resolve_pin",
    "resolve_pin_error_hint",
    "normalize_netlist",
]
