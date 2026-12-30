"""Deterministic IEEE/ANSI SVG Schematic & Digital Waveform Renderer.

100% Python 3.12 standard library only (zero third-party packages, offline).

Public API:
    render_schematic_svg(netlist: dict, erc_result: dict | None = None, theme: str = "light") -> str
    render_waveform_svg(
        waveform: dict[str, list],
        title: str = "时序仿真波形",
        theme: str = "light",
        meta: dict | None = None,
    ) -> str
    audit_svg_text_overlaps(svg_str: str) -> list[str]
"""

from __future__ import annotations

import html
import math
from pathlib import Path
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any
import xml.etree.ElementTree as ET

try:
    import chips as _chips_mod
except ImportError as _exc:
    _here = str(Path(__file__).resolve().parent)
    if _here not in sys.path:
        sys.path.insert(0, _here)
    import chips as _chips_mod  # Single source of truth; raises ImportError explicitly if missing


# ---------------------------------------------------------------------------
# Constants & Color Palettes
# ---------------------------------------------------------------------------

FONT_FAMILY = "Consolas, 'Cascadia Mono', 'Microsoft YaHei', 'Segoe UI', sans-serif"

POWER_VCC_NAMES = {"VCC", "+5V", "5V", "VDD", "HIGH", "1"}
POWER_GND_NAMES = {"GND", "0V", "VSS", "LOW", "0"}

TRACK_PITCH = 14.0
MIN_CHANNEL_W = 54.0
STUB_LEN = 16.0
BUBBLE_R = 4.5
JUMP_R = 5.0
ROW_PAD_TOP = 34.0
ROW_PAD_BOT = 34.0
COMP_GAP_Y = 30.0
TOP_CHAN_PAD = 34.0
BOT_CHAN_PAD = 28.0
CANVAS_MARGIN_X = 44.0
HEADER_H = 66.0
FOOTER_H_BASE = 98.0

_THEMES: dict[str, dict[str, Any]] = {
    "light": {
        "bg": "#FFFFFF",
        "grid": "#E5E7EB",
        "surface": "#F8FAFC",
        "surface_alt": "#F1F5F9",
        "border": "#CBD5E1",
        "stroke": "#1E293B",
        "body_fill": "#FFFFFF",
        "ic_fill": "#F8FAFC",
        "ic_header": "#EFF6FF",
        "text": "#0F172A",
        "text_muted": "#475569",
        "pin_num": "#64748B",
        "vcc": "#DC2626",
        "gnd": "#475569",
        "port_in_fill": "#EFF6FF",
        "port_in_stroke": "#2563EB",
        "port_out_fill": "#ECFDF5",
        "port_out_stroke": "#059669",
        "seg7_bg": "#1E293B",
        "seg7_on": "#EF4444",
        "seg7_off": "#334155",
        "badge_pass_bg": "#DCFCE7",
        "badge_pass_fg": "#166534",
        "badge_warn_bg": "#FEF3C7",
        "badge_warn_fg": "#92400E",
        "badge_fail_bg": "#FEE2E2",
        "badge_fail_fg": "#991B1B",
        "wave_stripe": "#F8FAFC",
        "wave_grid": "#CBD5E1",
        "wave_clk": "#2563EB",
        "wave_rst": "#DC2626",
        "wave_out": "#059669",
        "wave_sig": "#D97706",
        "wave_z": "#64748B",
        "wave_x": "#EF4444",
        "wave_x_fill": "#FEE2E2",
        "wires": [
            "#1D4ED8",  # royal blue
            "#047857",  # emerald
            "#B45309",  # amber dark
            "#7C3AED",  # violet
            "#BE123C",  # rose
            "#0369A1",  # sky dark
            "#4338CA",  # indigo
            "#0F766E",  # teal
            "#9A3412",  # burnt orange
            "#334155",  # slate
        ],
    },
    "dark": {
        "bg": "#0F172A",
        "grid": "#1E293B",
        "surface": "#1E293B",
        "surface_alt": "#263348",
        "border": "#475569",
        "stroke": "#E2E8F0",
        "body_fill": "#162032",
        "ic_fill": "#1E293B",
        "ic_header": "#1E3A5F",
        "text": "#F8FAFC",
        "text_muted": "#CBD5E1",
        "pin_num": "#94A3B8",
        "vcc": "#F87171",
        "gnd": "#94A3B8",
        "port_in_fill": "#1E3A5F",
        "port_in_stroke": "#60A5FA",
        "port_out_fill": "#064E3B",
        "port_out_stroke": "#34D399",
        "seg7_bg": "#020617",
        "seg7_on": "#F87171",
        "seg7_off": "#1E293B",
        "badge_pass_bg": "#064E3B",
        "badge_pass_fg": "#6EE7B7",
        "badge_warn_bg": "#78350F",
        "badge_warn_fg": "#FDE68A",
        "badge_fail_bg": "#7F1D1D",
        "badge_fail_fg": "#FCA5A5",
        "wave_stripe": "#162032",
        "wave_grid": "#334155",
        "wave_clk": "#60A5FA",
        "wave_rst": "#F87171",
        "wave_out": "#34D399",
        "wave_sig": "#FBBF24",
        "wave_z": "#94A3B8",
        "wave_x": "#F87171",
        "wave_x_fill": "#450A0A",
        "wires": [
            "#60A5FA",
            "#34D399",
            "#FBBF24",
            "#A78BFA",
            "#FB7185",
            "#38BDF8",
            "#818CF8",
            "#2DD4BF",
            "#FB923C",
            "#CBD5E1",
        ],
    },
}


# ---------------------------------------------------------------------------
# Chip lookup helpers (single source of truth: chips.py)
# ---------------------------------------------------------------------------

def _get_chip_def(chip_name: str) -> dict[str, Any] | None:
    if not chip_name:
        return None
    return _chips_mod.get_chip(chip_name)


def _get_unit_pins(chip_def: dict[str, Any] | None, unit_id: str) -> dict[str, dict[str, Any]]:
    if not chip_def:
        return {}
    units = chip_def.get("units") or {}
    if not units:
        return {}
    uid = (unit_id or "").strip().upper()
    if uid in units:
        return units[uid]
    for k, v in units.items():
        if str(k).upper() == uid:
            return v
    # fallback to first unit when unit is empty or unmatched
    return next(iter(units.values()))


def _package_id(comp_id: str) -> str:
    """Extract physical IC package id, e.g. 'U1A' -> 'U1', 'U12B' -> 'U12', 'R1' -> 'R1'."""
    m = re.match(r"^([A-Za-z]+\d+)[A-Za-z]*$", comp_id.strip())
    return m.group(1).upper() if m else comp_id.strip().upper()


def _natural_sort_key(text: str) -> list[Any]:
    return [int(tok) if tok.isdigit() else tok.upper() for tok in re.split(r"(\d+)", str(text))]


def _esc(s: Any) -> str:
    return html.escape(str(s), quote=True)


def _fmt(v: float) -> str:
    return f"{v:.1f}"


def _text_width_est(text: str, font_size: float = 12.0) -> float:
    """Conservative monospace/CJK glyph width estimate for zero-clip sizing."""
    w = 0.0
    for ch in str(text):
        w += font_size * (1.02 if ord(ch) > 127 else 0.62)
    return w


def _is_vcc_name(name: str) -> bool:
    return name.strip().upper() in POWER_VCC_NAMES


def _is_gnd_name(name: str) -> bool:
    return name.strip().upper() in POWER_GND_NAMES


def _normalize_pin_active(pin_name: str, pin_meta: dict[str, Any]) -> str:
    act = str(pin_meta.get("active", "high")).lower()
    if act in ("low", "negedge", "posedge", "high"):
        return act
    uname = pin_name.upper()
    if uname in ("CLK", "CP", "CK"):
        return "posedge"
    if uname.endswith("_N") or uname.startswith("~") or uname.startswith("/"):
        return "low"
    return "high"


def _is_clock_pin(pin_name: str, pin_meta: dict[str, Any]) -> bool:
    act = str(pin_meta.get("active", "")).lower()
    if "edge" in act:
        return True
    uname = pin_name.upper().strip("~/_")
    return uname in ("CLK", "CP", "CK")


def _clean_pin_display(pin_name: str) -> tuple[str, bool]:
    """Return (display_label, needs_overline)."""
    s = pin_name.strip()
    if s.startswith("~") or s.startswith("/"):
        return s[1:], True
    if s.endswith("_N") and len(s) > 2:
        return s[:-2], True
    return s, False


def _infer_led_color(value: str) -> str:
    v = (value or "").lower()
    if any(k in v for k in ("green", "绿", "grn", "g")):
        return "#22C55E"
    if any(k in v for k in ("yellow", "amber", "黄", "yel", "y")):
        return "#F59E0B"
    if any(k in v for k in ("blue", "蓝", "blu")):
        return "#3B82F6"
    if any(k in v for k in ("white", "白")):
        return "#E2E8F0"
    return "#EF4444"


def _pin_sort_key(pin_name: str, pin_meta: dict[str, Any], side: str) -> tuple[int, list[Any]]:
    u = pin_name.upper()
    if side == "left":
        if _is_clock_pin(pin_name, pin_meta):
            return (0, _natural_sort_key(u))
        if u in ("D", "A", "B", "C"):
            return (1, _natural_sort_key(u))
        if re.match(r"^(D|A|I|1A|2A)\d+", u):
            return (2, _natural_sort_key(u))
        if u.startswith("S") or u in ("DSR", "DSL", "DIR", "D_U"):
            return (3, _natural_sort_key(u))
        if any(k in u for k in ("EN", "LD", "LOAD", "CTEN", "LT", "BI", "RBI", "OE", "E1", "E2", "E3", "E_")):
            return (4, _natural_sort_key(u))
        return (5, _natural_sort_key(u))
    if side == "right":
        if u == "Q":
            return (0, [0])
        if u in ("Q_N", "~Q", "W_N"):
            return (1, [0])
        if re.match(r"^(Q|Y|1Y|2Y|B|Z)\d*", u):
            return (2, _natural_sort_key(u))
        if u in ("a", "b", "c", "d", "e", "f", "g", "dp"):
            return (3, ["ABCDEFGD".find(u[0])])
        return (4, _natural_sort_key(u))
    return (0, _natural_sort_key(u))


# ---------------------------------------------------------------------------
# Internal Schematic Data Model
# ---------------------------------------------------------------------------

@dataclass
class PinInst:
    comp_id: str
    name: str
    phys_pin: str
    direction: str      # "in", "out", "io"
    side: str           # "left", "right", "top", "bottom"
    active: str         # "high", "low", "posedge", "negedge"
    local_x: float = 0.0
    local_y: float = 0.0
    anchor_x: float = 0.0  # on body edge (or bubble edge)
    anchor_y: float = 0.0
    world_x: float = 0.0   # tip of lead stub
    world_y: float = 0.0
    net: str | None = None
    is_clock: bool = False
    needs_overline: bool = False
    display: str = ""
    is_od: bool = False
    is_tristate: bool = False


@dataclass
class NodeInst:
    node_id: str
    kind: str           # "comp", "in_port", "out_port"
    chip: str = ""
    unit: str = ""
    label: str = ""
    value: str = ""
    symbol_type: str = "ic_box"
    category: str = "ic"
    output_type: str = "totem"
    package_pins: int | None = None
    vcc_pin: int | None = None
    gnd_pin: int | None = None
    pins: dict[str, PinInst] = field(default_factory=dict)
    # geometry centered at (cx, cy)
    body_w: float = 80.0
    body_h: float = 60.0
    left_ext: float = STUB_LEN
    right_ext: float = STUB_LEN
    top_ext: float = STUB_LEN
    bot_ext: float = STUB_LEN
    cx: float = 0.0
    cy: float = 0.0
    col: int = 0
    row: int = 0
    port_kind: str = "signal"  # for in_port: clock|reset_n|reset|signal

    @property
    def body_x1(self) -> float:
        return self.cx - self.body_w / 2.0

    @property
    def body_y1(self) -> float:
        return self.cy - self.body_h / 2.0

    @property
    def body_x2(self) -> float:
        return self.cx + self.body_w / 2.0

    @property
    def body_y2(self) -> float:
        return self.cy + self.body_h / 2.0

    @property
    def outer_x1(self) -> float:
        return self.body_x1 - self.left_ext

    @property
    def outer_x2(self) -> float:
        return self.body_x2 + self.right_ext

    @property
    def outer_y1(self) -> float:
        return self.body_y1 - self.top_ext

    @property
    def outer_y2(self) -> float:
        return self.body_y2 + self.bot_ext


@dataclass
class Segment:
    net: str
    color: str
    x1: float
    y1: float
    x2: float
    y2: float
    is_power: bool = False

    def normalized(self) -> "Segment":
        if abs(self.y1 - self.y2) < 1e-6:
            if self.x1 > self.x2:
                return Segment(self.net, self.color, self.x2, self.y1, self.x1, self.y2, self.is_power)
            return Segment(self.net, self.color, self.x1, self.y1, self.x2, self.y1, self.is_power)
        if abs(self.x1 - self.x2) < 1e-6:
            if self.y1 > self.y2:
                return Segment(self.net, self.color, self.x1, self.y2, self.x2, self.y1, self.is_power)
            return Segment(self.net, self.color, self.x1, self.y1, self.x1, self.y2, self.is_power)
        return self

    @property
    def is_horiz(self) -> bool:
        return abs(self.y1 - self.y2) < 1e-6 and abs(self.x2 - self.x1) > 1e-4

    @property
    def is_vert(self) -> bool:
        return abs(self.x1 - self.x2) < 1e-6 and abs(self.y2 - self.y1) > 1e-4


# ---------------------------------------------------------------------------
# Symbol Sizing & Exact Pin Anchor Geometry
# ---------------------------------------------------------------------------

def _or_back_x(x_left: float, bh: float, y_rel: float) -> float:
    """Exact x on concave quadratic Bezier back curve of OR gate at height y_rel."""
    y_top = -bh / 2.0
    t = max(0.0, min(1.0, (y_rel - y_top) / bh))
    # Control point is at (x_left + 16, 0)
    return x_left + 2.0 * t * (1.0 - t) * 16.0


def _build_component_geometry(node: NodeInst, used_pin_names: set[str]) -> None:
    """Populate local pin coords, body_w/h, and stub extents on NodeInst."""
    st = node.symbol_type
    chip_def = _get_chip_def(node.chip)
    unit_pins = _get_unit_pins(chip_def, node.unit)

    # Ensure every referenced pin exists in node.pins even if chip db misses an alias
    pin_map: dict[str, dict[str, Any]] = {}
    for pname, pmeta in unit_pins.items():
        pin_map[pname] = dict(pmeta)

    for ref_p in sorted(used_pin_names):
        if ref_p in pin_map:
            continue
        # case-insensitive match
        matched = next((k for k in pin_map if k.upper() == ref_p.upper()), None)
        if matched is not None:
            continue
        # Package-level IC power pins (VCC/VDD/GND/VSS) are documented in the BOM footer;
        # do not synthesize bogus extra signal input pins on gate/IC bodies when explicitly wired in nets.
        if (
            node.category != "peripheral"
            and ref_p.upper() in ("VCC", "VDD", "GND", "VSS")
            and (node.vcc_pin is not None or node.gnd_pin is not None)
        ):
            continue
        # synthesize graceful pin meta so renderer never drops a net
        inferred_dir = "out" if ref_p.upper().startswith(("Q", "Y", "Z", "W", "OUT", "RCO", "CO", "MAX")) else "in"
        inferred_side = "right" if inferred_dir == "out" else "left"
        if "PRE" in ref_p.upper():
            inferred_side = "top"
        elif "CLR" in ref_p.upper() or "OE" in ref_p.upper():
            inferred_side = "bottom"
        pin_map[ref_p] = {
            "pin": "?",
            "dir": inferred_dir,
            "side": inferred_side,
            "active": "low" if ref_p.upper().endswith("_N") else ("posedge" if ref_p.upper() in ("CLK", "CP") else "high"),
            "desc": "",
        }

    # Build PinInst objects
    pins: dict[str, PinInst] = {}
    for pname, pmeta in pin_map.items():
        disp, overline = _clean_pin_display(pname)
        act = _normalize_pin_active(pname, pmeta)
        direction = str(pmeta.get("dir", "in")).lower()
        side = str(pmeta.get("side", "right" if direction == "out" else "left")).lower()
        if side not in ("left", "right", "top", "bottom"):
            side = "right" if direction == "out" else "left"
        is_clk = _is_clock_pin(pname, pmeta)
        pins[pname] = PinInst(
            comp_id=node.node_id,
            name=pname,
            phys_pin=str(pmeta.get("pin", "")),
            direction=direction,
            side=side,
            active=act,
            is_clock=is_clk,
            needs_overline=overline,
            display=disp,
            is_od=(node.output_type == "open_drain" and direction == "out"),
            is_tristate=(node.output_type == "tristate" and direction == "out"),
        )

    # ---- Logic gates: and / nand / or / nor / xor / xnor ----
    if st in ("and", "nand", "or", "nor", "xor", "xnor"):
        left_pins = sorted([p for p in pins.values() if p.side == "left"], key=lambda p: _natural_sort_key(p.name))
        right_pins = [p for p in pins.values() if p.side == "right"]
        inverted = st in ("nand", "nor", "xnor")
        n_in = max(len(left_pins), 2)
        node.body_w = 58.0
        node.body_h = 44.0 if n_in <= 2 else (58.0 if n_in == 3 else 72.0)
        node.left_ext = STUB_LEN + (8.0 if st in ("xor", "xnor") else 0.0)
        node.right_ext = STUB_LEN + (2.0 * BUBBLE_R if inverted else 0.0)
        node.top_ext = 20.0
        node.bot_ext = 18.0

        span = node.body_h - 18.0
        for i, p in enumerate(left_pins):
            if len(left_pins) == 1:
                yr = 0.0
            else:
                yr = -span / 2.0 + (span * i / (len(left_pins) - 1))
            if st in ("or", "nor"):
                p.anchor_x = _or_back_x(-node.body_w / 2.0, node.body_h, yr)
            elif st in ("xor", "xnor"):
                p.anchor_x = _or_back_x(-node.body_w / 2.0 - 7.0, node.body_h, yr)
            else:
                p.anchor_x = -node.body_w / 2.0
            p.anchor_y = yr
            p.local_x = -node.body_w / 2.0 - node.left_ext
            p.local_y = yr

        for i, p in enumerate(right_pins):
            yr = 0.0 if len(right_pins) == 1 else (-10.0 + 20.0 * i / (len(right_pins) - 1))
            p.anchor_x = node.body_w / 2.0 + (2.0 * BUBBLE_R if inverted else 0.0)
            p.anchor_y = yr
            p.local_x = node.body_w / 2.0 + node.right_ext
            p.local_y = yr

    # ---- Inverter (NOT) ----
    elif st == "not":
        node.body_w = 42.0
        node.body_h = 38.0
        node.left_ext = STUB_LEN
        node.right_ext = STUB_LEN + 2.0 * BUBBLE_R
        node.top_ext = 18.0
        node.bot_ext = 16.0
        for p in pins.values():
            if p.side == "left":
                p.anchor_x = -node.body_w / 2.0
                p.anchor_y = 0.0
                p.local_x = -node.body_w / 2.0 - node.left_ext
                p.local_y = 0.0
            else:
                p.anchor_x = node.body_w / 2.0 + 2.0 * BUBBLE_R
                p.anchor_y = 0.0
                p.local_x = node.body_w / 2.0 + node.right_ext
                p.local_y = 0.0

    # ---- 3-state Buffer ----
    elif st in ("buf", "tri_buf_l", "tri_buf_h"):
        node.body_w = 44.0
        node.body_h = 40.0
        node.left_ext = STUB_LEN
        node.right_ext = STUB_LEN
        node.top_ext = 26.0
        node.bot_ext = 18.0
        for p in pins.values():
            if p.side == "left":
                p.anchor_x = -node.body_w / 2.0
                p.anchor_y = 0.0
                p.local_x = -node.body_w / 2.0 - node.left_ext
                p.local_y = 0.0
            elif p.side == "right":
                p.anchor_x = node.body_w / 2.0
                p.anchor_y = 0.0
                p.local_x = node.body_w / 2.0 + node.right_ext
                p.local_y = 0.0
            elif p.side == "top":
                # intersects slant edge at x = -1, y = -10.5
                p.anchor_x = -1.0
                p.anchor_y = -10.5 - (2.0 * BUBBLE_R if p.active == "low" else 0.0)
                p.local_x = -1.0
                p.local_y = -node.body_h / 2.0 - STUB_LEN
            else:
                p.anchor_x = -1.0
                p.anchor_y = 10.5 + (2.0 * BUBBLE_R if p.active == "low" else 0.0)
                p.local_x = -1.0
                p.local_y = node.body_h / 2.0 + STUB_LEN

    # ---- D Flip-Flop (74HC74) ----
    elif st == "dff":
        node.body_w = 108.0
        node.body_h = 120.0
        node.left_ext = STUB_LEN + 10.0
        node.right_ext = STUB_LEN + 10.0 + 2.0 * BUBBLE_R
        node.top_ext = STUB_LEN + 2.0 * BUBBLE_R + 22.0
        node.bot_ext = STUB_LEN + 2.0 * BUBBLE_R + 22.0
        left_pins = sorted([p for p in pins.values() if p.side == "left"], key=lambda p: (0 if not p.is_clock else 1, p.name))
        right_pins = sorted([p for p in pins.values() if p.side == "right"], key=lambda p: (0 if p.name.upper() == "Q" else 1, p.name))
        for i, p in enumerate(left_pins):
            yr = -20.0 if i == 0 else (30.0 if len(left_pins) == 2 else -20.0 + 50.0 * i / max(1, len(left_pins) - 1))
            p.anchor_x = -node.body_w / 2.0
            p.anchor_y = yr
            p.local_x = -node.body_w / 2.0 - node.left_ext
            p.local_y = yr
        for i, p in enumerate(right_pins):
            yr = -20.0 if i == 0 else (30.0 if len(right_pins) == 2 else -20.0 + 50.0 * i / max(1, len(right_pins) - 1))
            bub = 2.0 * BUBBLE_R if p.active == "low" else 0.0
            p.anchor_x = node.body_w / 2.0 + bub
            p.anchor_y = yr
            p.local_x = node.body_w / 2.0 + node.right_ext
            p.local_y = yr
        for p in pins.values():
            if p.side == "top":
                bub = 2.0 * BUBBLE_R if p.active == "low" else 0.0
                p.anchor_x = 0.0
                p.anchor_y = -node.body_h / 2.0 - bub
                p.local_x = 0.0
                p.local_y = -node.body_h / 2.0 - bub - STUB_LEN
            elif p.side == "bottom":
                bub = 2.0 * BUBBLE_R if p.active == "low" else 0.0
                p.anchor_x = 0.0
                p.anchor_y = node.body_h / 2.0 + bub
                p.local_x = 0.0
                p.local_y = node.body_h / 2.0 + bub + STUB_LEN

    # ---- Peripherals: LED / RES / SEG7 / SW / PULLUP ----
    elif st == "led":
        node.body_w = 40.0
        node.body_h = 30.0
        node.left_ext = STUB_LEN
        node.right_ext = STUB_LEN
        node.top_ext = 20.0
        node.bot_ext = 16.0
        for p in pins.values():
            if p.name.upper() in ("A", "P1", "IN") or p.side == "left":
                p.anchor_x = -node.body_w / 2.0
                p.anchor_y = 0.0
                p.local_x = -node.body_w / 2.0 - node.left_ext
                p.local_y = 0.0
            else:
                p.anchor_x = node.body_w / 2.0
                p.anchor_y = 0.0
                p.local_x = node.body_w / 2.0 + node.right_ext
                p.local_y = 0.0

    elif st == "res":
        node.body_w = 48.0
        node.body_h = 22.0
        node.left_ext = STUB_LEN
        node.right_ext = STUB_LEN
        node.top_ext = 18.0
        node.bot_ext = 16.0
        plist = list(pins.values())
        for idx, p in enumerate(plist):
            if idx == 0 or p.name.upper() in ("P1", "A", "IN"):
                p.anchor_x = -node.body_w / 2.0
                p.anchor_y = 0.0
                p.local_x = -node.body_w / 2.0 - node.left_ext
                p.local_y = 0.0
            else:
                p.anchor_x = node.body_w / 2.0
                p.anchor_y = 0.0
                p.local_x = node.body_w / 2.0 + node.right_ext
                p.local_y = 0.0

    elif st == "seg7":
        node.body_w = 104.0
        node.body_h = 196.0
        node.left_ext = STUB_LEN + 6.0
        node.right_ext = STUB_LEN
        node.top_ext = 26.0
        node.bot_ext = 26.0
        left_pins = sorted(
            [p for p in pins.values() if p.side == "left"],
            key=lambda p: (["A", "B", "C", "D", "E", "F", "G", "DP"].index(p.name.upper()) if p.name.upper() in ["A", "B", "C", "D", "E", "F", "G", "DP"] else 99, p.name),
        )
        for i, p in enumerate(left_pins):
            yr = -77.0 + i * 22.0
            p.anchor_x = -node.body_w / 2.0
            p.anchor_y = yr
            p.local_x = -node.body_w / 2.0 - node.left_ext
            p.local_y = yr
        for p in pins.values():
            if p.side == "top":
                p.anchor_x = 0.0
                p.anchor_y = -node.body_h / 2.0
                p.local_x = 0.0
                p.local_y = -node.body_h / 2.0 - STUB_LEN
            elif p.side == "bottom":
                p.anchor_x = 0.0
                p.anchor_y = node.body_h / 2.0
                p.local_x = 0.0
                p.local_y = node.body_h / 2.0 + STUB_LEN
            elif p.side == "right":
                p.anchor_x = node.body_w / 2.0
                p.anchor_y = 0.0
                p.local_x = node.body_w / 2.0 + STUB_LEN
                p.local_y = 0.0

    elif st == "sw":
        has_left_pin = len(pins) >= 2 or any(p.side == "left" for p in pins.values())
        node.body_w = 56.0
        node.body_h = 36.0
        node.left_ext = STUB_LEN if has_left_pin else 10.0
        node.right_ext = STUB_LEN
        node.top_ext = 18.0
        node.bot_ext = 16.0
        plist = list(pins.values())
        if len(plist) >= 2:
            for idx, p in enumerate(plist):
                if idx == 0 or p.side == "left" or p.name.upper() in ("IN", "P1", "A", "COM"):
                    p.side = "left"
                    p.anchor_x = -node.body_w / 2.0
                    p.anchor_y = 0.0
                    p.local_x = -node.body_w / 2.0 - node.left_ext
                    p.local_y = 0.0
                else:
                    p.side = "right"
                    p.anchor_x = node.body_w / 2.0
                    p.anchor_y = 0.0
                    p.local_x = node.body_w / 2.0 + node.right_ext
                    p.local_y = 0.0
        else:
            for p in plist:
                p.side = "right"
                p.anchor_x = node.body_w / 2.0
                p.anchor_y = 0.0
                p.local_x = node.body_w / 2.0 + STUB_LEN
                p.local_y = 0.0

    elif st == "pullup":
        lbl_str = f"{node.node_id} {node.value or '10kΩ'}".strip()
        node.body_w = 24.0
        node.body_h = 44.0
        node.left_ext = 14.0
        node.right_ext = max(44.0, _text_width_est(lbl_str, 11.0) + 18.0)
        node.top_ext = 26.0
        node.bot_ext = STUB_LEN
        for p in pins.values():
            p.side = "bottom"
            p.anchor_x = 0.0
            p.anchor_y = node.body_h / 2.0
            p.local_x = 0.0
            p.local_y = node.body_h / 2.0 + STUB_LEN

    # ---- Generic / MSI IC Box & CD4007 MOSFET Array ----
    else:
        left_pins = sorted([p for p in pins.values() if p.side == "left"], key=lambda p: _pin_sort_key(p.name, {"active": p.active}, "left"))
        right_pins = sorted([p for p in pins.values() if p.side == "right"], key=lambda p: _pin_sort_key(p.name, {"active": p.active}, "right"))
        top_pins = sorted([p for p in pins.values() if p.side == "top"], key=lambda p: _natural_sort_key(p.name))
        bot_pins = sorted([p for p in pins.values() if p.side == "bottom"], key=lambda p: _natural_sort_key(p.name))

        header_h = 38.0 if node.label else 26.0
        top_inner_pad = (22.0 if top_pins else 8.0) + header_h
        bot_inner_pad = 26.0 if bot_pins else 14.0

        pitch_y = 22.0
        n_side = max(len(left_pins), len(right_pins), 2)
        node.body_h = max(108.0, top_inner_pad + bot_inner_pad + (n_side - 1) * pitch_y + 22.0)

        max_lw = max((_text_width_est(p.display, 11.5) for p in left_pins), default=18.0)
        max_rw = max((_text_width_est(p.display, 11.5) for p in right_pins), default=18.0)
        title_str = f"{node.node_id}: {node.chip}"
        title_w = max(_text_width_est(title_str, 12.0), _text_width_est(node.label, 11.0) if node.label else 0.0)

        # Generous horizontal spacing for top/bottom pins so labels like BI_RBO / LD / ENP / ENT never touch
        top_pitch = max(46.0, max((_text_width_est(p.display, 11.0) + 18.0 for p in top_pins), default=46.0))
        bot_pitch = max(46.0, max((_text_width_est(p.display, 11.0) + 18.0 for p in bot_pins), default=46.0))
        top_w = len(top_pins) * top_pitch + 24.0
        bot_w = len(bot_pins) * bot_pitch + 24.0
        node.body_w = max(144.0, max_lw + max_rw + 56.0, title_w + 28.0, top_w, bot_w)

        node.left_ext = STUB_LEN + 20.0
        node.right_ext = STUB_LEN + 18.0
        node.top_ext = (STUB_LEN + 28.0) if top_pins else 18.0
        node.bot_ext = (STUB_LEN + 28.0) if bot_pins else 18.0

        # Place left/right pins inside the safe middle band below header/top labels
        mid_top = -node.body_h / 2.0 + top_inner_pad + 10.0
        mid_bot = node.body_h / 2.0 - bot_inner_pad - 6.0
        mid_cy = (mid_top + mid_bot) / 2.0

        total_lh = (len(left_pins) - 1) * pitch_y if left_pins else 0.0
        start_ly = mid_cy - total_lh / 2.0
        for i, p in enumerate(left_pins):
            yr = start_ly + i * pitch_y
            bub = 2.0 * BUBBLE_R if (p.active == "low" and not p.is_clock) else 0.0
            p.anchor_x = -node.body_w / 2.0 - bub
            p.anchor_y = yr
            p.local_x = -node.body_w / 2.0 - node.left_ext
            p.local_y = yr

        total_rh = (len(right_pins) - 1) * pitch_y if right_pins else 0.0
        start_ry = mid_cy - total_rh / 2.0
        for i, p in enumerate(right_pins):
            yr = start_ry + i * pitch_y
            bub = 2.0 * BUBBLE_R if p.active == "low" else 0.0
            p.anchor_x = node.body_w / 2.0 + bub
            p.anchor_y = yr
            p.local_x = node.body_w / 2.0 + node.right_ext
            p.local_y = yr

        for i, p in enumerate(top_pins):
            span_t = (len(top_pins) - 1) * top_pitch
            xr = 0.0 if len(top_pins) == 1 else (-span_t / 2.0 + i * top_pitch)
            bub = 2.0 * BUBBLE_R if p.active == "low" else 0.0
            p.anchor_x = xr
            p.anchor_y = -node.body_h / 2.0 - bub
            p.local_x = xr
            p.local_y = -node.body_h / 2.0 - bub - STUB_LEN

        for i, p in enumerate(bot_pins):
            span_b = (len(bot_pins) - 1) * bot_pitch
            xr = 0.0 if len(bot_pins) == 1 else (-span_b / 2.0 + i * bot_pitch)
            bub = 2.0 * BUBBLE_R if p.active == "low" else 0.0
            p.anchor_x = xr
            p.anchor_y = node.body_h / 2.0 + bub
            p.local_x = xr
            p.local_y = node.body_h / 2.0 + bub + STUB_LEN

    node.pins = pins


def _sync_pin_world_coords(node: NodeInst) -> None:
    for p in node.pins.values():
        p.world_x = node.cx + p.local_x
        p.world_y = node.cy + p.local_y


# ---------------------------------------------------------------------------
# Netlist Parsing & Column-Based Topological Layout
# ---------------------------------------------------------------------------

def _resolve_node_pin(nodes: dict[str, NodeInst], token: str) -> PinInst | None:
    if "." not in token:
        return None
    cid, pname = token.split(".", 1)
    cid = cid.strip()
    pname = pname.strip()
    node = nodes.get(cid)
    if node is None:
        # case-insensitive match
        key = next((k for k in nodes if k.upper() == cid.upper()), None)
        if key is None:
            return None
        node = nodes[key]
    if pname in node.pins:
        return node.pins[pname]
    p_key = next((k for k in node.pins if k.upper() == pname.upper()), None)
    if p_key is not None:
        return node.pins[p_key]
    # Alias common variants
    aliases = {
        "~Q": "Q_N", "QN": "Q_N", "QBAR": "Q_N",
        "~PRE": "PRE_N", "PREN": "PRE_N", "SD_N": "PRE_N", "SET_N": "PRE_N",
        "~CLR": "CLR_N", "CLRN": "CLR_N", "RD_N": "CLR_N", "MR_N": "CLR_N", "RST_N": "CLR_N",
        "~LD": "LD_N", "LDN": "LD_N", "PE_N": "LD_N",
        "~LOAD": "LOAD_N", "LOADN": "LOAD_N",
        "~OE": "OE_N", "OEN": "OE_N", "G_N": "OE_N",
        "~E": "E_N", "EN_N": "E_N",
        "~W": "W_N", "WN": "W_N",
        "~RCO": "RCO_N", "RCON": "RCO_N",
        "~CTEN": "CTEN_N", "CTENN": "CTEN_N",
        "CP": "CLK", "CK": "CLK",
        "1A": "A", "1B": "B", "1Y": "Y",
        "D/U": "D_U", "BI/RBO_N": "BI_RBO_N", "MAX/MIN": "MAX_MIN",
    }
    alt = aliases.get(pname.upper())
    if alt:
        p_key = next((k for k in node.pins if k.upper() == alt.upper()), None)
        if p_key is not None:
            return node.pins[p_key]
    return None


def _build_scene(netlist: dict[str, Any]) -> tuple[
    dict[str, NodeInst],
    list[tuple[str, list[str]]],
    dict[str, list[tuple[str, PinInst]]],
    list[dict[str, Any]],
]:
    """Build NodeInst dictionary, signal nets, local power pin attachments, and package BOM."""
    norm = netlist
    if _chips_mod is not None and hasattr(_chips_mod, "normalize_netlist"):
        try:
            norm = _chips_mod.normalize_netlist(netlist)
        except Exception:
            norm = netlist

    raw_comps = norm.get("components") or []
    raw_inputs = norm.get("inputs") or []
    raw_outputs = norm.get("outputs") or []
    raw_nets = norm.get("nets") or []

    # First pass: collect referenced pin names per component
    comp_used_pins: dict[str, set[str]] = defaultdict(set)
    for net in raw_nets:
        for tok in net.get("nodes") or []:
            tok_s = str(tok).strip()
            if "." in tok_s:
                cid, pname = tok_s.split(".", 1)
                comp_used_pins[cid.strip()].add(pname.strip())

    nodes: dict[str, NodeInst] = {}
    pkg_map: dict[str, dict[str, Any]] = {}

    for c in raw_comps:
        cid = str(c.get("id", "")).strip()
        if not cid:
            continue
        chip_name = str(c.get("chip", "")).strip()
        unit = str(c.get("unit", "") or "").strip()
        chip_def = _get_chip_def(chip_name)
        canon_chip = chip_def.get("name", chip_name) if chip_def else chip_name
        category = str(chip_def.get("category", "ic")) if chip_def else "ic"
        sym_type = str(chip_def.get("symbol_type", "ic_box")) if chip_def else "ic_box"
        out_type = str(chip_def.get("output_type", "totem")) if chip_def else "totem"
        pkg_pins = chip_def.get("package_pins") if chip_def else None
        vcc_pin = chip_def.get("vcc_pin") if chip_def else None
        gnd_pin = chip_def.get("gnd_pin") if chip_def else None

        if not unit and chip_def and chip_def.get("units"):
            # infer unit from trailing letter of id e.g. U1A -> A
            m = re.match(r"^[A-Za-z]+\d+([A-Za-z]+)$", cid)
            if m and m.group(1).upper() in chip_def["units"]:
                unit = m.group(1).upper()
            else:
                unit = next(iter(chip_def["units"].keys()))

        node = NodeInst(
            node_id=cid,
            kind="comp",
            chip=canon_chip,
            unit=unit,
            label=str(c.get("label", "") or ""),
            value=str(c.get("value", "") or ""),
            symbol_type=sym_type,
            category=category,
            output_type=out_type,
            package_pins=pkg_pins,
            vcc_pin=vcc_pin,
            gnd_pin=gnd_pin,
        )
        _build_component_geometry(node, comp_used_pins.get(cid, set()))
        nodes[cid] = node

        # Record physical package for footer BOM
        if category != "peripheral":
            pid = _package_id(cid)
            if pid not in pkg_map:
                pkg_map[pid] = {
                    "pkg": pid,
                    "chip": canon_chip,
                    "pins": pkg_pins,
                    "vcc": vcc_pin,
                    "gnd": gnd_pin,
                    "units": [],
                }
            if cid not in pkg_map[pid]["units"]:
                pkg_map[pid]["units"].append(cid)

    # Create input port nodes
    input_name_set: set[str] = set()
    for inp in raw_inputs:
        if isinstance(inp, str):
            name, kind = inp.strip(), "signal"
        else:
            name = str(inp.get("name", "")).strip()
            kind = str(inp.get("kind", "signal")).strip()
        if not name:
            continue
        input_name_set.add(name)
        pid = f"__IN__{name}"
        w = max(56.0, _text_width_est(name, 12.0) + (28.0 if kind == "clock" else 18.0))
        node = NodeInst(
            node_id=pid,
            kind="in_port",
            label=name,
            symbol_type="port_in",
            category="port",
            port_kind=kind,
            body_w=w,
            body_h=24.0,
            left_ext=8.0,
            right_ext=10.0,
            top_ext=10.0,
            bot_ext=10.0,
        )
        node.pins["OUT"] = PinInst(
            comp_id=pid, name="OUT", phys_pin="", direction="out", side="right",
            active="high", anchor_x=w / 2.0, anchor_y=0.0,
            local_x=w / 2.0 + 10.0, local_y=0.0, display=name,
        )
        nodes[pid] = node

    # Create output port nodes
    out_net_map: dict[str, list[str]] = defaultdict(list)
    for out in raw_outputs:
        if isinstance(out, str):
            oname, onet = out.strip(), out.strip()
        else:
            oname = str(out.get("name", "")).strip()
            onet = str(out.get("net", oname)).strip()
        if not oname:
            continue
        pid = f"__OUT__{oname}"
        w = max(56.0, _text_width_est(oname, 12.0) + 18.0)
        node = NodeInst(
            node_id=pid,
            kind="out_port",
            label=oname,
            symbol_type="port_out",
            category="port",
            body_w=w,
            body_h=24.0,
            left_ext=10.0,
            right_ext=8.0,
            top_ext=10.0,
            bot_ext=10.0,
        )
        node.pins["IN"] = PinInst(
            comp_id=pid, name="IN", phys_pin="", direction="in", side="left",
            active="high", anchor_x=-w / 2.0, anchor_y=0.0,
            local_x=-w / 2.0 - 10.0, local_y=0.0, display=oname,
        )
        nodes[pid] = node
        out_net_map[onet].append(pid)

    # Separate power attachments from signal nets
    signal_nets: list[tuple[str, list[str]]] = []
    power_pins: dict[str, list[tuple[str, PinInst]]] = {"VCC": [], "GND": []}

    for net in raw_nets:
        nname = str(net.get("name", "")).strip()
        raw_nodes = [str(x).strip() for x in (net.get("nodes") or []) if str(x).strip()]
        if not raw_nodes:
            continue

        is_vcc = _is_vcc_name(nname) or any(_is_vcc_name(x) for x in raw_nodes)
        is_gnd = _is_gnd_name(nname) or any(_is_gnd_name(x) for x in raw_nodes)

        resolved_refs: list[str] = []
        for tok in raw_nodes:
            if _is_vcc_name(tok) or _is_gnd_name(tok):
                continue
            if "." in tok:
                p = _resolve_node_pin(nodes, tok)
                if p is None:
                    continue
                if is_vcc and not is_gnd:
                    p.net = "VCC"
                    power_pins["VCC"].append((nname, p))
                elif is_gnd and not is_vcc:
                    p.net = "GND"
                    power_pins["GND"].append((nname, p))
                else:
                    p.net = nname
                    resolved_refs.append(f"{p.comp_id}.{p.name}")
            elif tok in input_name_set:
                pid = f"__IN__{tok}"
                nodes[pid].pins["OUT"].net = nname
                resolved_refs.append(f"{pid}.OUT")

        # Attach output port flags matching this net name
        if nname in out_net_map:
            for opid in out_net_map.pop(nname):
                nodes[opid].pins["IN"].net = nname
                if is_vcc and not is_gnd:
                    power_pins["VCC"].append((nname, nodes[opid].pins["IN"]))
                elif is_gnd and not is_vcc:
                    power_pins["GND"].append((nname, nodes[opid].pins["IN"]))
                else:
                    resolved_refs.append(f"{opid}.IN")

        # Deduplicate while preserving order
        seen: set[str] = set()
        dedup = []
        for r in resolved_refs:
            if r not in seen:
                seen.add(r)
                dedup.append(r)

        if not is_vcc and not is_gnd and len(dedup) >= 2:
            signal_nets.append((nname, dedup))

    # Any unmatched output ports named directly like an input
    for onet, opids in out_net_map.items():
        if onet in input_name_set:
            pid = f"__IN__{onet}"
            refs = [f"{pid}.OUT"] + [f"{op}.IN" for op in opids]
            signal_nets.append((onet, refs))

    bom = sorted(pkg_map.values(), key=lambda b: _natural_sort_key(b["pkg"]))
    return nodes, signal_nets, power_pins, bom


def _assign_columns_and_rows(
    nodes: dict[str, NodeInst],
    signal_nets: list[tuple[str, list[str]]],
) -> list[list[NodeInst]]:
    """Topological left-to-right column layout with cycle breaking at sequential ICs."""
    comp_ids = [nid for nid, n in nodes.items() if n.kind == "comp"]
    in_ids = [nid for nid, n in nodes.items() if n.kind == "in_port"]
    out_ids = [nid for nid, n in nodes.items() if n.kind == "out_port"]

    seq_cats = {"ff", "counter", "shift", "latch"}
    is_seq = {nid: (nodes[nid].category in seq_cats) for nid in comp_ids}
    is_periph = {nid: (nodes[nid].category == "peripheral") for nid in comp_ids}

    # Build directed component edges (driver -> sink), skipping self-edges
    adj: dict[str, set[str]] = defaultdict(set)
    rev: dict[str, set[str]] = defaultdict(set)
    all_adj: dict[str, set[str]] = defaultdict(set)

    for _nname, refs in signal_nets:
        drivers: list[str] = []
        sinks: list[str] = []
        for r in refs:
            cid, pname = r.split(".", 1)
            p = nodes[cid].pins[pname]
            if p.direction == "out":
                drivers.append(cid)
            elif p.direction == "in":
                sinks.append(cid)
            else:
                # passive/io: treat resistor/led based on side
                if nodes[cid].category == "peripheral":
                    if p.side == "left":
                        sinks.append(cid)
                    else:
                        drivers.append(cid)
                else:
                    sinks.append(cid)
        for d in drivers:
            for s in sinks:
                if d == s:
                    continue
                all_adj[d].add(s)
                all_adj[s].add(d)
                # Break feedback edges leaving sequential elements when targeting earlier logic
                if nodes[d].kind == "comp" and nodes[s].kind == "comp":
                    if is_seq.get(d, False) and not is_periph.get(s, False):
                        # Still record if sink is another seq stage driven directly (shift chain)
                        # Check later cleanly — treat seq->gate as feedback!
                        if not is_seq.get(s, False):
                            continue
                    adj[d].add(s)
                    rev[s].add(d)
                elif nodes[d].kind == "in_port" and nodes[s].kind == "comp":
                    adj[d].add(s)
                    rev[s].add(d)

    # Topological layering: separate pre-seq (feedback/input), seq, post-seq (decoders/OD inverters/outputs), peripherals
    has_seq = any(is_seq.values())
    # Build combinational-only forward adjacency (never crossing through seq elements)
    comb_fwd: dict[str, set[str]] = defaultdict(set)
    comb_rev: dict[str, set[str]] = defaultdict(set)
    direct_from_seq: set[str] = set()
    direct_to_seq: set[str] = set()
    direct_to_out: set[str] = set()

    for _nn, refs in signal_nets:
        drvs = [r.split(".", 1)[0] for r in refs if nodes[r.split(".", 1)[0]].pins[r.split(".", 1)[1]].direction == "out"]
        snks = [r.split(".", 1)[0] for r in refs if nodes[r.split(".", 1)[0]].pins[r.split(".", 1)[1]].direction != "out"]
        for d in drvs:
            for s in snks:
                if d == s:
                    continue
                if is_seq.get(d, False) and not is_seq.get(s, False) and not is_periph.get(s, False) and nodes[s].kind == "comp":
                    direct_from_seq.add(s)
                elif is_seq.get(s, False) and not is_seq.get(d, False) and nodes[d].kind == "comp":
                    direct_to_seq.add(d)
                elif (nodes[s].kind == "out_port" or is_periph.get(s, False)) and nodes[d].kind == "comp":
                    direct_to_out.add(d)
                if nodes[d].kind == "comp" and nodes[s].kind == "comp" and not is_seq.get(d, False) and not is_seq.get(s, False):
                    if not is_periph.get(d, False) and not is_periph.get(s, False):
                        comb_fwd[d].add(s)
                        comb_rev[s].add(d)

    def _bfs(starts: set[str], graph: dict[str, set[str]]) -> set[str]:
        seen = set(starts)
        q = list(starts)
        while q:
            u = q.pop(0)
            for v in graph.get(u, ()):
                if v not in seen:
                    seen.add(v)
                    q.append(v)
        return seen

    reach_from_seq = _bfs(direct_from_seq, comb_fwd)
    feeds_seq = _bfs(direct_to_seq, comb_rev)

    # A combinational node belongs AFTER sequential ICs if it's transitively driven by seq outputs
    # AND does NOT transitively feed back into any sequential IC input!
    pre_comb = [
        cid for cid in comp_ids
        if not is_seq[cid] and not is_periph[cid]
        and not (has_seq and cid in reach_from_seq and cid not in feeds_seq)
    ]
    seq_list = [cid for cid in comp_ids if is_seq[cid]]
    post_comb = [
        cid for cid in comp_ids
        if not is_seq[cid] and not is_periph[cid] and cid not in pre_comb
    ]
    in_periph_list = [
        cid for cid in comp_ids
        if is_periph[cid] and nodes[cid].symbol_type == "sw"
    ]
    periph_list = [
        cid for cid in comp_ids
        if is_periph[cid] and nodes[cid].symbol_type != "sw"
    ]

    # Longest-path layering helper (cycle-safe)
    def _topo_layers(group: list[str], start_col: int) -> dict[str, int]:
        if not group:
            return {}
        gset = set(group)
        depth: dict[str, int] = {cid: 0 for cid in group}
        for _ in range(len(group) + 2):
            changed = False
            for u in group:
                for v in adj.get(u, ()):
                    if v in gset and depth[v] < depth[u] + 1:
                        depth[v] = min(len(group) - 1, depth[u] + 1)
                        changed = True
            if not changed:
                break
        return {cid: start_col + depth[cid] for cid in group}

    col_assign: dict[str, int] = {}
    for nid in in_ids:
        col_assign[nid] = 0

    next_col = 1
    if in_periph_list:
        two_pin_sw = [cid for cid in in_periph_list if len(nodes[cid].pins) >= 2]
        one_pin_sw = [cid for cid in in_periph_list if len(nodes[cid].pins) < 2]
        # 1-pin logic toggle switches are input sources: place alongside input ports in col 0
        for cid in one_pin_sw:
            col_assign[cid] = 0
        # 2-pin inline switches sit directly after input ports before combinational logic
        if two_pin_sw:
            for cid in two_pin_sw:
                col_assign[cid] = next_col
            next_col += 1
    if pre_comb:
        pre_map = _topo_layers(pre_comb, next_col)
        col_assign.update(pre_map)
        next_col = max(pre_map.values()) + 1

    if seq_list:
        # Order direct seq->seq chains left to right only when strictly acyclic & <= 3 stages
        # For counters/LFSRs of same FF type, keeping them stacked in 1 clean vertical column looks BEST
        # (unless it's a pure multi-stage shift or explicit pipeline of distinct ICs).
        same_ff_col = all(nodes[c].chip == "74HC74" for c in seq_list) or len(seq_list) <= 3
        if same_ff_col:
            # Wait: check if a 2-FF divider or 3-FF LFSR is cleaner left-to-right or vertical stack!
            # Vertical stack keeps CLK/CLR_N/PRE_N buses crystal clean and compact!
            for cid in seq_list:
                col_assign[cid] = next_col
            next_col += 1
        else:
            seq_map = _topo_layers(seq_list, next_col)
            col_assign.update(seq_map)
            next_col = max(seq_map.values()) + 1

    if post_comb:
        # Build local edges inside post_comb (also including seq->post_comb handled by start_col)
        post_map = _topo_layers(post_comb, next_col)
        col_assign.update(post_map)
        next_col = max(post_map.values()) + 1

    if periph_list:
        # Layer RES -> LED chains horizontally across columns!
        p_depth: dict[str, int] = {cid: 0 for cid in periph_list}
        pset = set(periph_list)
        for _ in range(len(periph_list) + 1):
            changed = False
            for _nn, refs in signal_nets:
                pnodes = [r.split(".", 1)[0] for r in refs if r.split(".", 1)[0] in pset]
                if len(pnodes) == 2:
                    a, b = pnodes
                    # RES before LED, LED before SEG7
                    order = {"res": 0, "led": 1, "seg7": 2, "pullup": 0, "sw": -1}
                    oa = order.get(nodes[a].symbol_type, 1)
                    ob = order.get(nodes[b].symbol_type, 1)
                    if oa < ob and p_depth[b] < p_depth[a] + 1:
                        p_depth[b] = p_depth[a] + 1
                        changed = True
                    elif ob < oa and p_depth[a] < p_depth[b] + 1:
                        p_depth[a] = p_depth[b] + 1
                        changed = True
            if not changed:
                break
        for cid in periph_list:
            col_assign[cid] = next_col + p_depth[cid]
        next_col += max(p_depth.values()) + 1

    for nid in out_ids:
        col_assign[nid] = next_col

    # Pack into non-empty contiguous columns
    used_cols = sorted(set(col_assign.values()))
    col_remap = {old: idx for idx, old in enumerate(used_cols)}
    columns: list[list[NodeInst]] = [[] for _ in used_cols]
    for nid, old_c in col_assign.items():
        cidx = col_remap[old_c]
        nodes[nid].col = cidx
        columns[cidx].append(nodes[nid])

    # Map each input switch to its shared-net input port (if any) so they sit cleanly adjacent in col 0
    sw_paired_in: dict[str, str] = {}
    for _nn, refs in signal_nets:
        nids_in_net = [r.split(".", 1)[0] for r in refs]
        ports_here = [nid for nid in nids_in_net if nodes[nid].kind == "in_port"]
        sws_here = [nid for nid in nids_in_net if nodes[nid].kind == "comp" and nodes[nid].symbol_type == "sw"]
        if ports_here and sws_here:
            for sw_id in sws_here:
                sw_paired_in.setdefault(sw_id, ports_here[0])

    # Initial natural ordering inside each column
    for cidx, col_nodes in enumerate(columns):
        if cidx == 0:
            # Put CLK first, control/signals (with paired switches right beside them) next, RST_N near bottom
            def _in_key(n: NodeInst) -> tuple[int, list[Any], int, list[Any]]:
                base = nodes[sw_paired_in[n.node_id]] if n.node_id in sw_paired_in else n
                is_sw_sub = 1 if n.node_id in sw_paired_in else 0
                lbl = base.label if base.kind != "comp" else base.node_id
                if base.port_kind == "clock" or lbl.upper() in ("CLK", "CP"):
                    grp = 0
                elif base.port_kind in ("reset_n", "reset") or "RST" in lbl.upper() or "CLR" in lbl.upper():
                    grp = 2
                else:
                    grp = 1
                return (grp, _natural_sort_key(lbl), is_sw_sub, _natural_sort_key(n.node_id))
            col_nodes.sort(key=_in_key)
        else:
            col_nodes.sort(key=lambda n: _natural_sort_key(n.label if n.kind != "comp" else n.node_id))

    # Barycenter ordering (2 forward + 2 backward passes) to minimize crossings
    def _order_by_barycenter(col_idx: int, ref_cols: list[int]) -> None:
        col_nodes = columns[col_idx]
        if len(col_nodes) <= 1:
            return
        pos_map: dict[str, float] = {}
        for rc in ref_cols:
            if 0 <= rc < len(columns):
                rc_list = columns[rc]
                for idx, rn in enumerate(rc_list):
                    pos_map[rn.node_id] = (idx + 0.5) / max(1, len(rc_list))
        scored: list[tuple[float, int, NodeInst]] = []
        for idx, n in enumerate(col_nodes):
            nbrs = [pos_map[nb] for nb in all_adj.get(n.node_id, ()) if nb in pos_map]
            score = (sum(nbrs) / len(nbrs)) if nbrs else ((idx + 0.5) / len(col_nodes))
            scored.append((score, idx, n))
        scored.sort(key=lambda t: (t[0], t[1]))
        columns[col_idx] = [t[2] for t in scored]

    for _ in range(2):
        for ci in range(1, len(columns)):
            _order_by_barycenter(ci, [ci - 1])
        for ci in range(len(columns) - 2, 0, -1):
            _order_by_barycenter(ci, [ci + 1])

    for ci, col_nodes in enumerate(columns):
        for ri, n in enumerate(col_nodes):
            n.row = ri

    return columns


# ---------------------------------------------------------------------------
# Orthogonal Channel Router (Mathematically Zero IC-Body Crossing!)
# ---------------------------------------------------------------------------

def _route_schematic(
    columns: list[list[NodeInst]],
    nodes: dict[str, NodeInst],
    signal_nets: list[tuple[str, list[str]]],
    power_pins: dict[str, list[tuple[str, PinInst]]],
    palette: dict[str, Any],
) -> tuple[list[Segment], list[tuple[float, float, str]], list[tuple[str, float, float, str]], float, float, float, float]:
    """Place columns/rows, allocate dedicated Manhattan tracks, and return geometry.

    Returns:
        (segments, junctions, net_labels, content_x1, content_y1, content_x2, content_y2)
    """
    n_cols = len(columns)

    # First estimate vertical height of each column so we can center columns vertically
    col_heights: list[float] = []
    for col_nodes in columns:
        if not col_nodes:
            col_heights.append(0.0)
            continue
        h = 0.0
        for i, n in enumerate(col_nodes):
            slot_h = n.top_ext + n.body_h + n.bot_ext
            if n.kind == "comp":
                slot_h += ROW_PAD_TOP + ROW_PAD_BOT
            h += slot_h
            if i < len(col_nodes) - 1:
                h += COMP_GAP_Y
        col_heights.append(h)

    max_col_h = max(col_heights, default=160.0)

    # Classify each signal net as:
    #   - direct_adj: single source column c (right pin) -> sink(s) column c+1 (left pin)
    #   - top_bus: feedback nets (src col >= sink col) or nets touching top pins
    #   - bot_bus: clock/reset nets or nets touching bottom pins or multi-hop nets
    net_info: list[dict[str, Any]] = []
    for idx, (nname, refs) in enumerate(signal_nets):
        pin_objs: list[PinInst] = []
        for r in refs:
            cid, pname = r.split(".", 1)
            pin_objs.append(nodes[cid].pins[pname])
        cols_used = sorted({nodes[p.comp_id].col for p in pin_objs})
        sides_used = {p.side for p in pin_objs}

        is_clk = nname.upper() in ("CLK", "CP", "CK") or any(p.is_clock for p in pin_objs)
        is_rst = any(k in nname.upper() for k in ("RST", "CLR", "MR", "RESET"))

        # Identify driver pin(s)
        drv_pins = [p for p in pin_objs if p.direction == "out"]
        snk_pins = [p for p in pin_objs if p.direction != "out"]
        if not drv_pins:
            drv_pins = [pin_objs[0]]
            snk_pins = pin_objs[1:]

        is_feedback = any(nodes[d.comp_id].col >= nodes[s.comp_id].col for d in drv_pins for s in snk_pins)
        is_adj_simple = (
            len(cols_used) == 2
            and cols_used[1] == cols_used[0] + 1
            and all(p.side in ("left", "right") for p in pin_objs)
            and not is_feedback
            and not is_clk
            and not is_rst
            and all(
                (nodes[p.comp_id].col == cols_used[0] and p.side == "right")
                or (nodes[p.comp_id].col == cols_used[1] and p.side == "left")
                for p in pin_objs
            )
        )

        # Assign bus channel: top or bottom
        if is_adj_simple:
            bus = "local"
        elif is_clk or is_rst or "bottom" in sides_used:
            bus = "bot"
        elif is_feedback or "top" in sides_used:
            bus = "top"
        else:
            # Spread non-local forward nets cleanly: upper rows use top, lower rows use bot
            avg_row = sum(nodes[p.comp_id].row / max(1, len(columns[nodes[p.comp_id].col])) for p in pin_objs) / len(pin_objs)
            bus = "top" if avg_row < 0.5 else "bot"

        color = palette["vcc"] if nname.upper() in ("PRE_N", "~PRE") else (
            palette["wave_clk"] if is_clk else (
                palette["wave_rst"] if is_rst else palette["wires"][idx % len(palette["wires"])]
            )
        )
        net_info.append({
            "name": nname,
            "pins": pin_objs,
            "bus": bus,
            "color": color,
            "is_clk": is_clk,
            "is_rst": is_rst,
            "is_feedback": is_feedback,
        })

    # Pre-count vertical tracks required per vertical channel vc in [0..n_cols]
    # Vertical channel `vc` sits directly LEFT of column `vc` (vc=0 is left outer margin,
    # vc=i is between col i-1 and col i, vc=n_cols is right outer margin).
    def _pin_vc(p: PinInst) -> int:
        c = nodes[p.comp_id].col
        if p.side == "right":
            return c + 1
        if p.side == "left":
            return c
        # top/bottom pin jogs cleanly into left channel (unless col 0 -> right channel)
        return c if c > 0 else 1

    vc_nets: dict[int, list[str]] = defaultdict(list)
    top_tracks: list[str] = []
    bot_tracks: list[str] = []

    for info in net_info:
        nn = info["name"]
        touched_vcs = sorted({_pin_vc(p) for p in info["pins"]})
        # If every pin of this net lands in the exact same vertical channel, route locally
        # without reserving an unused top/bottom horizontal bus track or emitting a dangling tail!
        if len(touched_vcs) <= 1:
            info["bus"] = "local"
        if info["bus"] == "local":
            vc = touched_vcs[0]
            if nn not in vc_nets[vc]:
                vc_nets[vc].append(nn)
        else:
            if info["bus"] == "top":
                top_tracks.append(nn)
            else:
                bot_tracks.append(nn)
            for vc in touched_vcs:
                if nn not in vc_nets[vc]:
                    vc_nets[vc].append(nn)

    # Calculate x positions of columns with exact channel widths (NEVER cramped!)
    col_outer_w = [max((n.left_ext + n.body_w + n.right_ext for n in col_nodes), default=60.0) for col_nodes in columns]
    chan_w: list[float] = []
    for vc in range(n_cols + 1):
        nt = len(vc_nets.get(vc, []))
        # Add generous outer padding on both sides of vertical tracks
        needed = max(MIN_CHANNEL_W, (nt + 1) * TRACK_PITCH + 26.0)
        if vc in (0, n_cols):
            needed = max(24.0, (nt + 1) * TRACK_PITCH + 14.0)
        chan_w.append(needed)

    top_chan_h = max(TOP_CHAN_PAD, len(top_tracks) * TRACK_PITCH + TOP_CHAN_PAD + 14.0)
    bot_chan_h = max(BOT_CHAN_PAD, len(bot_tracks) * TRACK_PITCH + BOT_CHAN_PAD + 14.0)

    # Assign exact column X centers
    cur_x = CANVAS_MARGIN_X + chan_w[0]
    vc_x_start: list[float] = [CANVAS_MARGIN_X]
    col_cx: list[float] = []
    for ci in range(n_cols):
        max_l = max((n.body_w / 2.0 + n.left_ext for n in columns[ci]), default=30.0)
        max_r = max((n.body_w / 2.0 + n.right_ext for n in columns[ci]), default=30.0)
        cx = cur_x + max_l
        col_cx.append(cx)
        cur_x = cx + max_r
        vc_x_start.append(cur_x)
        cur_x += chan_w[ci + 1]

    total_right_x = cur_x + CANVAS_MARGIN_X

    # Reserve distinct horizontal escape lanes for top/bottom signal pins (zero collinear overlap!)
    ESCAPE_PITCH = 10.0
    sig_tb_top: dict[str, list[PinInst]] = defaultdict(list)
    sig_tb_bot: dict[str, list[PinInst]] = defaultdict(list)
    for info in net_info:
        for p in info["pins"]:
            if p.side == "top":
                sig_tb_top[p.comp_id].append(p)
            elif p.side == "bottom":
                sig_tb_bot[p.comp_id].append(p)

    # Expand vertical slot padding dynamically for components with multiple top/bottom signal pins
    node_esc_top_pad: dict[str, float] = {
        nid: max(0.0, (len(plist) - 1) * ESCAPE_PITCH + 6.0) if len(plist) > 1 else 0.0
        for nid, plist in sig_tb_top.items()
    }
    node_esc_bot_pad: dict[str, float] = {
        nid: max(0.0, (len(plist) - 1) * ESCAPE_PITCH + 6.0) if len(plist) > 1 else 0.0
        for nid, plist in sig_tb_bot.items()
    }

    # Recompute exact column heights including per-node escape padding
    col_heights = []
    for col_nodes in columns:
        if not col_nodes:
            col_heights.append(0.0)
            continue
        h = 0.0
        for i, n in enumerate(col_nodes):
            pad_t = (ROW_PAD_TOP if n.kind == "comp" else 0.0) + node_esc_top_pad.get(n.node_id, 0.0)
            pad_b = (ROW_PAD_BOT if n.kind == "comp" else 0.0) + node_esc_bot_pad.get(n.node_id, 0.0)
            h += pad_t + n.top_ext + n.body_h + n.bot_ext + pad_b
            if i < len(col_nodes) - 1:
                h += COMP_GAP_Y
        col_heights.append(h)
    max_col_h = max(col_heights, default=160.0)

    # Assign exact Y positions (body area starts below header + top horizontal channel)
    body_top_y = HEADER_H + top_chan_h
    for ci, col_nodes in enumerate(columns):
        ch = col_heights[ci]
        # Vertically center smaller columns neatly against the tallest column
        cur_y = body_top_y + max(0.0, (max_col_h - ch) * 0.45)
        for n in col_nodes:
            pad_t = (ROW_PAD_TOP if n.kind == "comp" else 0.0) + node_esc_top_pad.get(n.node_id, 0.0)
            pad_b = (ROW_PAD_BOT if n.kind == "comp" else 0.0) + node_esc_bot_pad.get(n.node_id, 0.0)
            n.cx = col_cx[ci]
            n.cy = cur_y + pad_t + n.top_ext + n.body_h / 2.0
            _sync_pin_world_coords(n)
            cur_y += pad_t + n.top_ext + n.body_h + n.bot_ext + pad_b + COMP_GAP_Y

    body_bot_y = body_top_y + max_col_h

    # Build track coordinate maps (strictly unique coordinate per net in each channel!)
    top_track_y: dict[str, float] = {}
    for ti, nn in enumerate(top_tracks):
        # Put innermost feedback closest to components, outer feedback higher
        top_track_y[nn] = body_top_y - 24.0 - ti * TRACK_PITCH

    bot_track_y: dict[str, float] = {}
    for ti, nn in enumerate(bot_tracks):
        bot_track_y[nn] = body_bot_y + 24.0 + ti * TRACK_PITCH

    # For vertical channels, sort nets by their vertical span or source Y to reduce crossings
    net_by_name = {i["name"]: i for i in net_info}
    vc_track_x: dict[tuple[int, str], float] = {}
    for vc, nlist in vc_nets.items():
        # Order vertical tracks stably: feedback/top nets slightly outward or sorted by min_y
        def _vc_sort_key(nn: str) -> tuple[int, float]:
            info = net_by_name[nn]
            ys = [p.world_y for p in info["pins"] if _pin_vc(p) == vc]
            return (0 if info["bus"] == "local" else (1 if info["bus"] == "top" else 2), sum(ys) / max(1, len(ys)))
        ordered = sorted(nlist, key=_vc_sort_key)
        x0 = vc_x_start[vc]
        usable_w = chan_w[vc]
        total_span = (len(ordered) - 1) * TRACK_PITCH
        offset = max(12.0, (usable_w - total_span) / 2.0)
        for ti, nn in enumerate(ordered):
            vc_track_x[(vc, nn)] = x0 + offset + ti * TRACK_PITCH

    # ---- River-route distinct escape Y per top/bottom signal pin (zero collinear overlap!) ----
    # Sort pins closest-to-target-track first -> innermost escape lane, farthest -> outermost!
    pin_escape_y: dict[tuple[str, str], float] = {}
    for _cid, plist in sig_tb_top.items():
        # Resolve target track x for each pin
        left_go = []
        right_go = []
        for p in plist:
            nn = p.net or ""
            vc = _pin_vc(p)
            tx = vc_track_x.get((vc, nn), p.world_x)
            (left_go if tx <= p.world_x else right_go).append(p)
        left_go.sort(key=lambda p: p.world_x)
        right_go.sort(key=lambda p: -p.world_x)
        idx_k = 0
        for grp in (left_go, right_go):
            for p in grp:
                pin_escape_y[(p.comp_id, p.name)] = p.world_y - idx_k * ESCAPE_PITCH
                idx_k += 1

    for _cid, plist in sig_tb_bot.items():
        left_go = []
        right_go = []
        for p in plist:
            nn = p.net or ""
            vc = _pin_vc(p)
            tx = vc_track_x.get((vc, nn), p.world_x)
            (left_go if tx <= p.world_x else right_go).append(p)
        left_go.sort(key=lambda p: p.world_x)
        right_go.sort(key=lambda p: -p.world_x)
        idx_k = 0
        for grp in (left_go, right_go):
            for p in grp:
                pin_escape_y[(p.comp_id, p.name)] = p.world_y + idx_k * ESCAPE_PITCH
                idx_k += 1

    # ---- Emit Orthogonal Manhattan Segments (with global collinear deconfliction) ----
    segments: list[Segment] = []
    net_labels: list[tuple[str, float, float, str]] = []
    all_comp_nodes = [n for col in columns for n in col if n.kind == "comp"]

    def _add_seg(net: str, color: str, x1: float, y1: float, x2: float, y2: float, is_power: bool = False) -> None:
        if math.hypot(x2 - x1, y2 - y1) < 0.25:
            return
        segments.append(Segment(net, color, x1, y1, x2, y2, is_power).normalized())

    def _hits_other_horiz(net: str, y: float, x1: float, x2: float) -> bool:
        lo, hi = min(x1, x2), max(x1, x2)
        if hi - lo < 0.25:
            return False
        for s in segments:
            if s.net != net and s.is_horiz and abs(s.y1 - y) < 2.0:
                if max(s.x1, lo) < min(s.x2, hi) - 0.25:
                    return True
        return False

    def _hits_comp_body_h(y: float, x1: float, x2: float) -> bool:
        lo, hi = min(x1, x2), max(x1, x2)
        for n in all_comp_nodes:
            if n.body_y1 + 0.5 < y < n.body_y2 - 0.5 and lo < n.body_x2 - 0.5 and hi > n.body_x1 + 0.5:
                return True
        return False

    def _alloc_clear_h_y(net: str, pref_y: float, x1: float, x2: float, step_dir: float) -> float:
        y = pref_y
        for _ in range(30):
            if not _hits_other_horiz(net, y, x1, x2) and not _hits_comp_body_h(y, x1, x2):
                return y
            y += step_dir * 8.0
        return pref_y

    for info in net_info:
        nn = info["name"]
        color = info["color"]
        pins: list[PinInst] = info["pins"]
        bus = info["bus"]

        if bus == "local":
            vc = _pin_vc(pins[0])
            tx = vc_track_x[(vc, nn)]
            ys: list[float] = []
            for p in pins:
                if p.side in ("left", "right"):
                    py = p.world_y
                    if _hits_other_horiz(nn, py, p.world_x, tx):
                        # Jog cleanly right outside pin tip to a free horizontal micro-track
                        stub_x = p.world_x + (6.0 if p.side == "right" else -6.0)
                        jy = _alloc_clear_h_y(nn, py + 7.0, stub_x, tx, 1.0)
                        _add_seg(nn, color, p.world_x, py, stub_x, py)
                        _add_seg(nn, color, stub_x, py, stub_x, jy)
                        _add_seg(nn, color, stub_x, jy, tx, jy)
                        ys.append(jy)
                    else:
                        _add_seg(nn, color, p.world_x, py, tx, py)
                        ys.append(py)
                else:
                    # Top/bottom pin in a single-vc local net: river-route to its dedicated escape Y
                    pref_jy = pin_escape_y.get((p.comp_id, p.name), p.world_y)
                    step_d = -1.0 if p.side == "top" else 1.0
                    jy = _alloc_clear_h_y(nn, pref_jy, p.world_x, tx, step_d)
                    _add_seg(nn, color, p.world_x, p.world_y, p.world_x, jy)
                    _add_seg(nn, color, p.world_x, jy, tx, jy)
                    ys.append(jy)
            if len(ys) >= 2:
                _add_seg(nn, color, tx, min(ys), tx, max(ys))
            # Only place a vertical trunk net label when it fits cleanly inside the channel without crossing sibling tracks or hitting next-column power symbols
            if len(ys) >= 2 and (max(ys) - min(ys)) > 48 and len(vc_nets.get(vc, [])) == 1 and not nn.startswith("__"):
                lbl_w = _text_width_est(nn, 11.0) + 6.0
                if tx + 4.0 + lbl_w <= vc_x_start[vc] + chan_w[vc] - 4.0:
                    net_labels.append((nn, tx + 4.0, (min(ys) + max(ys)) / 2.0 - 4.0, color))
            continue

        # Bus-routed net (top or bottom horizontal channel)
        hy = top_track_y[nn] if bus == "top" else bot_track_y[nn]
        by_vc: dict[int, list[PinInst]] = defaultdict(list)
        for p in pins:
            by_vc[_pin_vc(p)].append(p)

        bus_xs: list[float] = []
        need_bus_span = len(by_vc) >= 2
        for vc, vpins in by_vc.items():
            tx = vc_track_x[(vc, nn)]
            bus_xs.append(tx)
            all_y = [hy] if need_bus_span else []
            for p in vpins:
                if p.side in ("left", "right"):
                    py = p.world_y
                    if _hits_other_horiz(nn, py, p.world_x, tx):
                        stub_x = p.world_x + (6.0 if p.side == "right" else -6.0)
                        step_d = -1.0 if bus == "top" else 1.0
                        jy = _alloc_clear_h_y(nn, py + step_d * 7.0, stub_x, tx, step_d)
                        _add_seg(nn, color, p.world_x, py, stub_x, py)
                        _add_seg(nn, color, stub_x, py, stub_x, jy)
                        _add_seg(nn, color, stub_x, jy, tx, jy)
                        all_y.append(jy)
                    else:
                        _add_seg(nn, color, p.world_x, py, tx, py)
                        all_y.append(py)
                else:
                    # Top/bottom pin: step vertically to its dedicated river-routed escape Y,
                    # guaranteed clear of other nets and stacked IC bodies!
                    pref_jy = pin_escape_y.get((p.comp_id, p.name), p.world_y)
                    step_d = -1.0 if p.side == "top" else 1.0
                    jy = _alloc_clear_h_y(nn, pref_jy, p.world_x, tx, step_d)
                    _add_seg(nn, color, p.world_x, p.world_y, p.world_x, jy)
                    _add_seg(nn, color, p.world_x, jy, tx, jy)
                    all_y.append(jy)
            _add_seg(nn, color, tx, min(all_y), tx, max(all_y))

        if len(bus_xs) >= 2:
            hx1, hx2 = min(bus_xs), max(bus_xs)
            _add_seg(nn, color, hx1, hy, hx2, hy)
            # Clean label above the horizontal bus segment (compact, non-colliding)
            if hx2 - hx1 >= 34.0 and nn:
                lx = hx1 + 8.0
                ly = hy - 3.5
                net_labels.append((nn, lx, ly, color))

    # ---- Merge collinear touching/overlapping segments of the SAME net ----
    segments = _merge_collinear_segments(segments)

    # ---- Compute true electrical T-junction dots (degree >= 3 of SAME net) ----
    junctions = _compute_junction_dots(segments)

    content_x1 = 0.0
    content_y1 = 0.0
    content_x2 = total_right_x
    content_y2 = body_bot_y + bot_chan_h
    return segments, junctions, net_labels, content_x1, content_y1, content_x2, content_y2


def _merge_collinear_segments(segments: list[Segment]) -> list[Segment]:
    horiz: dict[tuple[str, str, int], list[tuple[float, float, bool]]] = defaultdict(list)
    vert: dict[tuple[str, str, int], list[tuple[float, float, bool]]] = defaultdict(list)
    others: list[Segment] = []

    for s in segments:
        sn = s.normalized()
        if sn.is_horiz:
            horiz[(sn.net, sn.color, round(sn.y1 * 10))].append((sn.x1, sn.x2, sn.is_power))
        elif sn.is_vert:
            vert[(sn.net, sn.color, round(sn.x1 * 10))].append((sn.y1, sn.y2, sn.is_power))
        else:
            others.append(sn)

    merged: list[Segment] = []
    for (net, color, y10), spans in horiz.items():
        y = y10 / 10.0
        spans.sort()
        cx1, cx2, cp = spans[0]
        for x1, x2, ip in spans[1:]:
            if x1 <= cx2 + 0.5:
                cx2 = max(cx2, x2)
                cp = cp or ip
            else:
                merged.append(Segment(net, color, cx1, y, cx2, y, cp))
                cx1, cx2, cp = x1, x2, ip
        merged.append(Segment(net, color, cx1, y, cx2, y, cp))

    for (net, color, x10), spans in vert.items():
        x = x10 / 10.0
        spans.sort()
        cy1, cy2, cp = spans[0]
        for y1, y2, ip in spans[1:]:
            if y1 <= cy2 + 0.5:
                cy2 = max(cy2, y2)
                cp = cp or ip
            else:
                merged.append(Segment(net, color, x, cy1, x, cy2, cp))
                cy1, cy2, cp = y1, y2, ip
        merged.append(Segment(net, color, x, cy1, x, cy2, cp))

    merged.extend(others)
    return merged


def _compute_junction_dots(segments: list[Segment]) -> list[tuple[float, float, str]]:
    """Return (x, y, color) ONLY at true electrical junctions (>= 3 departing directions of same net)."""
    by_net: dict[str, list[Segment]] = defaultdict(list)
    for s in segments:
        by_net[s.net].append(s)

    dots: list[tuple[float, float, str]] = []
    for net, segs in by_net.items():
        color = segs[0].color
        pts: set[tuple[int, int]] = set()
        for s in segs:
            pts.add((round(s.x1 * 10), round(s.y1 * 10)))
            pts.add((round(s.x2 * 10), round(s.y2 * 10)))
        for px10, py10 in pts:
            px, py = px10 / 10.0, py10 / 10.0
            dirs: set[str] = set()
            for s in segs:
                if s.is_horiz and abs(s.y1 - py) < 0.6:
                    if s.x1 < px - 0.5 and s.x2 >= px - 0.5:
                        dirs.add("L")
                    if s.x2 > px + 0.5 and s.x1 <= px + 0.5:
                        dirs.add("R")
                elif s.is_vert and abs(s.x1 - px) < 0.6:
                    if s.y1 < py - 0.5 and s.y2 >= py - 0.5:
                        dirs.add("U")
                    if s.y2 > py + 0.5 and s.y1 <= py + 0.5:
                        dirs.add("D")
            if len(dirs) >= 3:
                dots.append((px, py, color))
    return dots


# ---------------------------------------------------------------------------
# SVG Element Renderers (IEEE/ANSI Gates, ICs, Peripherals, Power, Wires)
# ---------------------------------------------------------------------------

def _render_power_symbol(pin: PinInst, kind: str, palette: dict[str, Any], offset_idx: int = 0) -> list[str]:
    """Render crisp local +5V T-bar or GND 3-bar earth directly attached to pin."""
    out: list[str] = []
    px, py = pin.world_x, pin.world_y
    ext = 10.0 + (offset_idx % 2) * 12.0

    if kind == "VCC":
        col = palette["vcc"]
        if pin.side == "left":
            x_end = px - ext
            out.append(f'<line x1="{_fmt(px)}" y1="{_fmt(py)}" x2="{_fmt(x_end)}" y2="{_fmt(py)}" stroke="{col}" stroke-width="1.6"/>')
            tx, ty = x_end, py - 10.0
            out.append(f'<line x1="{_fmt(x_end)}" y1="{_fmt(py)}" x2="{_fmt(tx)}" y2="{_fmt(ty)}" stroke="{col}" stroke-width="1.6"/>')
            out.append(f'<line x1="{_fmt(tx - 7)}" y1="{_fmt(ty)}" x2="{_fmt(tx + 7)}" y2="{_fmt(ty)}" stroke="{col}" stroke-width="2.2"/>')
            out.append(f'<text x="{_fmt(tx)}" y="{_fmt(ty - 4)}" text-anchor="middle" font-size="11" font-weight="700" fill="{col}">+5V</text>')
        elif pin.side == "right":
            x_end = px + ext
            out.append(f'<line x1="{_fmt(px)}" y1="{_fmt(py)}" x2="{_fmt(x_end)}" y2="{_fmt(py)}" stroke="{col}" stroke-width="1.6"/>')
            tx, ty = x_end, py - 10.0
            out.append(f'<line x1="{_fmt(x_end)}" y1="{_fmt(py)}" x2="{_fmt(tx)}" y2="{_fmt(ty)}" stroke="{col}" stroke-width="1.6"/>')
            out.append(f'<line x1="{_fmt(tx - 7)}" y1="{_fmt(ty)}" x2="{_fmt(tx + 7)}" y2="{_fmt(ty)}" stroke="{col}" stroke-width="2.2"/>')
            out.append(f'<text x="{_fmt(tx)}" y="{_fmt(ty - 4)}" text-anchor="middle" font-size="11" font-weight="700" fill="{col}">+5V</text>')
        elif pin.side == "top":
            ty = py - 8.0
            out.append(f'<line x1="{_fmt(px)}" y1="{_fmt(py)}" x2="{_fmt(px)}" y2="{_fmt(ty)}" stroke="{col}" stroke-width="1.6"/>')
            out.append(f'<line x1="{_fmt(px - 8)}" y1="{_fmt(ty)}" x2="{_fmt(px + 8)}" y2="{_fmt(ty)}" stroke="{col}" stroke-width="2.2"/>')
            out.append(f'<text x="{_fmt(px)}" y="{_fmt(ty - 4)}" text-anchor="middle" font-size="11" font-weight="700" fill="{col}">+5V</text>')
        else:
            ty = py + 10.0
            out.append(f'<line x1="{_fmt(px)}" y1="{_fmt(py)}" x2="{_fmt(px)}" y2="{_fmt(ty)}" stroke="{col}" stroke-width="1.6"/>')
            out.append(f'<line x1="{_fmt(px - 8)}" y1="{_fmt(ty)}" x2="{_fmt(px + 8)}" y2="{_fmt(ty)}" stroke="{col}" stroke-width="2.2"/>')
            out.append(f'<text x="{_fmt(px)}" y="{_fmt(ty + 12)}" text-anchor="middle" font-size="11" font-weight="700" fill="{col}">+5V</text>')
    else:
        col = palette["gnd"]
        if pin.side == "left":
            x_end = px - ext
            out.append(f'<line x1="{_fmt(px)}" y1="{_fmt(py)}" x2="{_fmt(x_end)}" y2="{_fmt(py)}" stroke="{col}" stroke-width="1.6"/>')
            gx, gy = x_end, py + 8.0
            out.append(f'<line x1="{_fmt(x_end)}" y1="{_fmt(py)}" x2="{_fmt(gx)}" y2="{_fmt(gy)}" stroke="{col}" stroke-width="1.6"/>')
        elif pin.side == "right":
            x_end = px + ext
            out.append(f'<line x1="{_fmt(px)}" y1="{_fmt(py)}" x2="{_fmt(x_end)}" y2="{_fmt(py)}" stroke="{col}" stroke-width="1.6"/>')
            gx, gy = x_end, py + 8.0
            out.append(f'<line x1="{_fmt(x_end)}" y1="{_fmt(py)}" x2="{_fmt(gx)}" y2="{_fmt(gy)}" stroke="{col}" stroke-width="1.6"/>')
        else:
            gx, gy = px, py + 8.0
            out.append(f'<line x1="{_fmt(px)}" y1="{_fmt(py)}" x2="{_fmt(gx)}" y2="{_fmt(gy)}" stroke="{col}" stroke-width="1.6"/>')
        out.append(f'<line x1="{_fmt(gx - 8)}" y1="{_fmt(gy)}" x2="{_fmt(gx + 8)}" y2="{_fmt(gy)}" stroke="{col}" stroke-width="1.9"/>')
        out.append(f'<line x1="{_fmt(gx - 5)}" y1="{_fmt(gy + 3.5)}" x2="{_fmt(gx + 5)}" y2="{_fmt(gy + 3.5)}" stroke="{col}" stroke-width="1.6"/>')
        out.append(f'<line x1="{_fmt(gx - 2.2)}" y1="{_fmt(gy + 7)}" x2="{_fmt(gx + 2.2)}" y2="{_fmt(gy + 7)}" stroke="{col}" stroke-width="1.4"/>')
    return out


def _render_power_groups(
    power_pins: dict[str, list[tuple[str, PinInst]]],
    palette: dict[str, Any],
) -> list[str]:
    """Render grouped local mini-bus + single +5V T-bar or GND earth per (comp_id, side, kind)."""
    out: list[str] = []
    groups: dict[tuple[str, str, str], list[PinInst]] = defaultdict(list)
    for kind in ("VCC", "GND"):
        for _nn, p in power_pins.get(kind, []):
            groups[(p.comp_id, p.side, kind)].append(p)

    for (_cid, side, kind), plist in groups.items():
        has_both = ((_cid, side, "VCC") in groups) and ((_cid, side, "GND") in groups)
        if len(plist) == 1:
            out.extend(_render_power_symbol(plist[0], kind, palette, offset_idx=(1 if (has_both and kind == "GND") else 0)))
            continue
        col = palette["vcc"] if kind == "VCC" else palette["gnd"]
        if side in ("left", "right"):
            plist.sort(key=lambda p: p.world_y)
            rail_off = 22.0 if (has_both and kind == "GND") else 10.0
            bus_x = (min(p.world_x for p in plist) - rail_off) if side == "left" else (max(p.world_x for p in plist) + rail_off)
            y_min = plist[0].world_y
            y_max = plist[-1].world_y
            for p in plist:
                out.append(f'<line x1="{_fmt(p.world_x)}" y1="{_fmt(p.world_y)}" x2="{_fmt(bus_x)}" y2="{_fmt(p.world_y)}" stroke="{col}" stroke-width="1.6"/>')
                if p.world_y not in (y_min, y_max):
                    out.append(f'<circle cx="{_fmt(bus_x)}" cy="{_fmt(p.world_y)}" r="2.6" fill="{col}"/>')
            out.append(f'<line x1="{_fmt(bus_x)}" y1="{_fmt(y_min)}" x2="{_fmt(bus_x)}" y2="{_fmt(y_max)}" stroke="{col}" stroke-width="1.8"/>')
            if kind == "VCC":
                ty = y_min - 11.0
                out.append(f'<line x1="{_fmt(bus_x)}" y1="{_fmt(y_min)}" x2="{_fmt(bus_x)}" y2="{_fmt(ty)}" stroke="{col}" stroke-width="1.6"/>')
                out.append(f'<line x1="{_fmt(bus_x - 7)}" y1="{_fmt(ty)}" x2="{_fmt(bus_x + 7)}" y2="{_fmt(ty)}" stroke="{col}" stroke-width="2.2"/>')
                out.append(f'<text x="{_fmt(bus_x)}" y="{_fmt(ty - 4)}" text-anchor="middle" font-size="11" font-weight="700" fill="{col}">+5V</text>')
            else:
                gy = y_max + 9.0
                out.append(f'<line x1="{_fmt(bus_x)}" y1="{_fmt(y_max)}" x2="{_fmt(bus_x)}" y2="{_fmt(gy)}" stroke="{col}" stroke-width="1.6"/>')
                out.append(f'<line x1="{_fmt(bus_x - 8)}" y1="{_fmt(gy)}" x2="{_fmt(bus_x + 8)}" y2="{_fmt(gy)}" stroke="{col}" stroke-width="1.9"/>')
                out.append(f'<line x1="{_fmt(bus_x - 5)}" y1="{_fmt(gy + 3.5)}" x2="{_fmt(bus_x + 5)}" y2="{_fmt(gy + 3.5)}" stroke="{col}" stroke-width="1.6"/>')
                out.append(f'<line x1="{_fmt(bus_x - 2.2)}" y1="{_fmt(gy + 7)}" x2="{_fmt(bus_x + 2.2)}" y2="{_fmt(gy + 7)}" stroke="{col}" stroke-width="1.4"/>')
        else:
            plist.sort(key=lambda p: p.world_x)
            rail_off = 18.0 if (has_both and kind == "GND") else 8.0
            bus_y = (min(p.world_y for p in plist) - rail_off) if side == "top" else (max(p.world_y for p in plist) + rail_off)
            x_min = plist[0].world_x
            x_max = plist[-1].world_x
            mx = (x_min + x_max) / 2.0
            for p in plist:
                out.append(f'<line x1="{_fmt(p.world_x)}" y1="{_fmt(p.world_y)}" x2="{_fmt(p.world_x)}" y2="{_fmt(bus_y)}" stroke="{col}" stroke-width="1.6"/>')
                if p.world_x not in (x_min, x_max):
                    out.append(f'<circle cx="{_fmt(p.world_x)}" cy="{_fmt(bus_y)}" r="2.6" fill="{col}"/>')
            out.append(f'<line x1="{_fmt(x_min)}" y1="{_fmt(bus_y)}" x2="{_fmt(x_max)}" y2="{_fmt(bus_y)}" stroke="{col}" stroke-width="1.8"/>')
            if kind == "VCC":
                ty = bus_y - 9.0 if side == "top" else bus_y + 10.0
                out.append(f'<line x1="{_fmt(mx)}" y1="{_fmt(bus_y)}" x2="{_fmt(mx)}" y2="{_fmt(ty)}" stroke="{col}" stroke-width="1.6"/>')
                out.append(f'<line x1="{_fmt(mx - 8)}" y1="{_fmt(ty)}" x2="{_fmt(mx + 8)}" y2="{_fmt(ty)}" stroke="{col}" stroke-width="2.2"/>')
                lbl_y = ty - 4.0 if side == "top" else ty + 12.0
                out.append(f'<text x="{_fmt(mx)}" y="{_fmt(lbl_y)}" text-anchor="middle" font-size="11" font-weight="700" fill="{col}">+5V</text>')
            else:
                gy = bus_y + 8.0
                out.append(f'<line x1="{_fmt(mx)}" y1="{_fmt(bus_y)}" x2="{_fmt(mx)}" y2="{_fmt(gy)}" stroke="{col}" stroke-width="1.6"/>')
                out.append(f'<line x1="{_fmt(mx - 8)}" y1="{_fmt(gy)}" x2="{_fmt(mx + 8)}" y2="{_fmt(gy)}" stroke="{col}" stroke-width="1.9"/>')
                out.append(f'<line x1="{_fmt(mx - 5)}" y1="{_fmt(gy + 3.5)}" x2="{_fmt(mx + 5)}" y2="{_fmt(gy + 3.5)}" stroke="{col}" stroke-width="1.6"/>')
                out.append(f'<line x1="{_fmt(mx - 2.2)}" y1="{_fmt(gy + 7)}" x2="{_fmt(mx + 2.2)}" y2="{_fmt(gy + 7)}" stroke="{col}" stroke-width="1.4"/>')
    return out


def _render_wires_with_jumps(
    segments: list[Segment],
    junctions: list[tuple[float, float, str]],
    net_labels: list[tuple[str, float, float, str]],
    palette: dict[str, Any],
) -> list[str]:
    """Draw vertical wires first, then horizontal wires with clean semicircular jump arcs."""
    out: list[str] = []
    vert_segs = [s for s in segments if s.is_vert]
    horiz_segs = [s for s in segments if s.is_horiz]
    bg = palette["bg"]

    # 1. Vertical segments
    out.append('<g id="wires-vertical" fill="none" stroke-linecap="round">')
    for s in vert_segs:
        out.append(
            f'<line x1="{_fmt(s.x1)}" y1="{_fmt(s.y1)}" x2="{_fmt(s.x2)}" y2="{_fmt(s.y2)}" '
            f'stroke="{s.color}" stroke-width="1.9"/>'
        )
    out.append("</g>")

    # 2. Horizontal segments with clean jump-over arcs where crossing a different net
    out.append('<g id="wires-horizontal" fill="none" stroke-linecap="round">')
    for hs in horiz_segs:
        crossings: list[float] = []
        for vs in vert_segs:
            if vs.net == hs.net:
                continue
            if hs.x1 + JUMP_R + 1.0 < vs.x1 < hs.x2 - JUMP_R - 1.0:
                if vs.y1 + 2.0 < hs.y1 < vs.y2 - 2.0:
                    crossings.append(vs.x1)
        if not crossings:
            out.append(
                f'<line x1="{_fmt(hs.x1)}" y1="{_fmt(hs.y1)}" x2="{_fmt(hs.x2)}" y2="{_fmt(hs.y2)}" '
                f'stroke="{hs.color}" stroke-width="1.9"/>'
            )
            continue

        # Deduplicate close crossings so arcs never overlap weirdly
        crossings.sort()
        filtered: list[float] = []
        for cx in crossings:
            if not filtered or cx - filtered[-1] >= 2.0 * JUMP_R + 2.0:
                filtered.append(cx)

        # Tiny background halo directly under the jump arc so crossing looks crisp
        for cx in filtered:
            out.append(
                f'<line x1="{_fmt(cx - JUMP_R)}" y1="{_fmt(hs.y1)}" x2="{_fmt(cx + JUMP_R)}" y2="{_fmt(hs.y1)}" '
                f'stroke="{bg}" stroke-width="4.2"/>'
            )

        d_parts = [f"M {_fmt(hs.x1)} {_fmt(hs.y1)}"]
        for cx in filtered:
            d_parts.append(f"L {_fmt(cx - JUMP_R)} {_fmt(hs.y1)}")
            d_parts.append(f"A {_fmt(JUMP_R)} {_fmt(JUMP_R)} 0 0 1 {_fmt(cx + JUMP_R)} {_fmt(hs.y1)}")
        d_parts.append(f"L {_fmt(hs.x2)} {_fmt(hs.y1)}")
        out.append(f'<path d="{" ".join(d_parts)}" stroke="{hs.color}" stroke-width="1.9"/>')
    out.append("</g>")

    # 3. Electrical T-junction dots ONLY
    out.append('<g id="junction-dots">')
    for jx, jy, jcol in junctions:
        out.append(f'<circle cx="{_fmt(jx)}" cy="{_fmt(jy)}" r="3.2" fill="{jcol}"/>')
    out.append("</g>")

    # 4. Crisp net labels with subtle background pill so text never obscures wires
    out.append('<g id="net-labels">')
    seen_lbl: set[tuple[str, int, int]] = set()
    for text, lx, ly, col in net_labels:
        key = (text, int(lx // 40), int(ly // 14))
        if key in seen_lbl:
            continue
        seen_lbl.add(key)
        tw = _text_width_est(text, 10.5) + 4.0
        out.append(
            f'<rect x="{_fmt(lx - 1.5)}" y="{_fmt(ly - 10.5)}" width="{_fmt(tw)}" height="12.5" '
            f'rx="2" fill="{bg}" fill-opacity="0.88"/>'
        )
        out.append(
            f'<text x="{_fmt(lx)}" y="{_fmt(ly)}" font-size="11" font-weight="600" fill="{col}">{_esc(text)}</text>'
        )
    out.append("</g>")
    return out


def _render_open_drain_marker(cx: float, cy: float, stroke: str) -> str:
    """IEEE/IEC open-drain output diamond with underline bar."""
    r = 4.6
    return (
        f'<g class="od-marker">'
        f'<polygon points="{_fmt(cx)},{_fmt(cy - r)} {_fmt(cx + r)},{_fmt(cy)} '
        f'{_fmt(cx)},{_fmt(cy + r)} {_fmt(cx - r)},{_fmt(cy)}" '
        f'fill="none" stroke="{stroke}" stroke-width="1.4"/>'
        f'<line x1="{_fmt(cx - r)}" y1="{_fmt(cy + r + 2.2)}" x2="{_fmt(cx + r)}" y2="{_fmt(cy + r + 2.2)}" '
        f'stroke="{stroke}" stroke-width="1.4"/>'
        f'</g>'
    )


def _render_tristate_marker(cx: float, cy: float, stroke: str) -> str:
    """IEEE 3-state output small inverted triangle."""
    return (
        f'<polygon points="{_fmt(cx - 4)},{_fmt(cy - 3.5)} {_fmt(cx + 4)},{_fmt(cy - 3.5)} '
        f'{_fmt(cx)},{_fmt(cy + 3.5)}" fill="none" stroke="{stroke}" stroke-width="1.2"/>'
    )


def _render_pin_label_with_overline(x: float, y: float, text: str, overline: bool, anchor: str, fill: str, size: float = 12.0) -> list[str]:
    out = [
        f'<text x="{_fmt(x)}" y="{_fmt(y)}" text-anchor="{anchor}" '
        f'font-size="{size:.1f}" font-weight="600" fill="{fill}">{_esc(text)}</text>'
    ]
    if overline:
        tw = _text_width_est(text, size) * 0.92
        if anchor == "start":
            lx1, lx2 = x, x + tw
        elif anchor == "end":
            lx1, lx2 = x - tw, x
        else:
            lx1, lx2 = x - tw / 2.0, x + tw / 2.0
        out.append(
            f'<line x1="{_fmt(lx1)}" y1="{_fmt(y - size + 1.5)}" x2="{_fmt(lx2)}" y2="{_fmt(y - size + 1.5)}" '
            f'stroke="{fill}" stroke-width="1.15"/>'
        )
    return out


def _render_node(node: NodeInst, palette: dict[str, Any]) -> list[str]:
    out: list[str] = []
    stroke = palette["stroke"]
    body_fill = palette["body_fill"]
    ic_fill = palette["ic_fill"]
    text_col = palette["text"]
    muted = palette["text_muted"]
    pnum_col = palette["pin_num"]
    cx, cy = node.cx, node.cy
    bw, bh = node.body_w, node.body_h
    x1, y1, x2, y2 = node.body_x1, node.body_y1, node.body_x2, node.body_y2

    out.append(f'<g id="node-{_esc(node.node_id)}">')

    # ---- Input Port Flag ----
    if node.kind == "in_port":
        pts = f"{_fmt(x1)},{_fmt(y1)} {_fmt(x2 - 9)},{_fmt(y1)} {_fmt(x2)},{_fmt(cy)} {_fmt(x2 - 9)},{_fmt(y2)} {_fmt(x1)},{_fmt(y2)}"
        fcol = palette["port_in_fill"]
        scol = palette["port_in_stroke"]
        if node.port_kind == "clock":
            scol = palette["wave_clk"]
        elif node.port_kind in ("reset_n", "reset"):
            scol = palette["wave_rst"]
        out.append(f'<polygon points="{pts}" fill="{fcol}" stroke="{scol}" stroke-width="1.7"/>')
        p = node.pins["OUT"]
        out.append(f'<line x1="{_fmt(cx + p.anchor_x)}" y1="{_fmt(cy)}" x2="{_fmt(p.world_x)}" y2="{_fmt(cy)}" stroke="{scol}" stroke-width="1.9"/>')
        if node.port_kind == "clock":
            # miniature square-wave glyph
            gx = x1 + 6.0
            out.append(
                f'<polyline points="{_fmt(gx)},{_fmt(cy + 4)} {_fmt(gx + 4)},{_fmt(cy + 4)} {_fmt(gx + 4)},{_fmt(cy - 4)} '
                f'{_fmt(gx + 9)},{_fmt(cy - 4)} {_fmt(gx + 9)},{_fmt(cy + 4)} {_fmt(gx + 13)},{_fmt(cy + 4)}" '
                f'fill="none" stroke="{scol}" stroke-width="1.3"/>'
            )
            out.append(f'<text x="{_fmt(cx + 5)}" y="{_fmt(cy + 4.2)}" text-anchor="middle" font-size="12" font-weight="700" fill="{scol}">{_esc(node.label)}</text>')
        else:
            out.append(f'<text x="{_fmt(cx - 2)}" y="{_fmt(cy + 4.2)}" text-anchor="middle" font-size="12" font-weight="700" fill="{scol}">{_esc(node.label)}</text>')
        out.append("</g>")
        return out

    # ---- Output Port Flag ----
    if node.kind == "out_port":
        pts = f"{_fmt(x1)},{_fmt(cy)} {_fmt(x1 + 9)},{_fmt(y1)} {_fmt(x2 - 5)},{_fmt(y1)} {_fmt(x2)},{_fmt(cy)} {_fmt(x2 - 5)},{_fmt(y2)} {_fmt(x1 + 9)},{_fmt(y2)}"
        fcol = palette["port_out_fill"]
        scol = palette["port_out_stroke"]
        out.append(f'<polygon points="{pts}" fill="{fcol}" stroke="{scol}" stroke-width="1.7"/>')
        p = node.pins["IN"]
        out.append(f'<line x1="{_fmt(p.world_x)}" y1="{_fmt(cy)}" x2="{_fmt(cx + p.anchor_x)}" y2="{_fmt(cy)}" stroke="{scol}" stroke-width="1.9"/>')
        out.append(f'<text x="{_fmt(cx + 2)}" y="{_fmt(cy + 4.2)}" text-anchor="middle" font-size="12" font-weight="700" fill="{scol}">{_esc(node.label)}</text>')
        out.append("</g>")
        return out

    st = node.symbol_type

    # ---- IEEE AND / NAND Gate ----
    if st in ("and", "nand"):
        r = bh / 2.0
        arc_x = x2 - r
        path_d = (
            f"M {_fmt(x1)} {_fmt(y1)} L {_fmt(arc_x)} {_fmt(y1)} "
            f"A {_fmt(r)} {_fmt(r)} 0 0 1 {_fmt(arc_x)} {_fmt(y2)} "
            f"L {_fmt(x1)} {_fmt(y2)} Z"
        )
        out.append(f'<path d="{path_d}" fill="{body_fill}" stroke="{stroke}" stroke-width="2.0" stroke-linejoin="round"/>')
        if st == "nand":
            out.append(f'<circle cx="{_fmt(x2 + BUBBLE_R)}" cy="{_fmt(cy)}" r="{_fmt(BUBBLE_R)}" fill="{body_fill}" stroke="{stroke}" stroke-width="1.9"/>')
        if node.output_type == "open_drain":
            out.append(_render_open_drain_marker(x2 - 14.0, cy, stroke))
        out.append(f'<text x="{_fmt(cx - (6 if node.output_type == "open_drain" else 2))}" y="{_fmt(cy + 4)}" text-anchor="middle" font-size="11" font-weight="700" fill="{muted}">&amp;</text>')
        # Label & chip id above/below gate
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y1 - 6)}" text-anchor="middle" font-size="12" font-weight="700" fill="{text_col}">{_esc(node.node_id)}</text>')
        sub = f"{node.chip}" + (" (OD)" if node.output_type == "open_drain" else "")
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y2 + 13)}" text-anchor="middle" font-size="11" fill="{muted}">{_esc(sub)}</text>')

    # ---- IEEE OR / NOR / XOR / XNOR Gate ----
    elif st in ("or", "nor", "xor", "xnor"):
        path_d = (
            f"M {_fmt(x1)} {_fmt(y1)} "
            f"Q {_fmt(x1 + bw * 0.62)} {_fmt(y1)} {_fmt(x2)} {_fmt(cy)} "
            f"Q {_fmt(x1 + bw * 0.62)} {_fmt(y2)} {_fmt(x1)} {_fmt(y2)} "
            f"Q {_fmt(x1 + 16.0)} {_fmt(cy)} {_fmt(x1)} {_fmt(y1)} Z"
        )
        out.append(f'<path d="{path_d}" fill="{body_fill}" stroke="{stroke}" stroke-width="2.0" stroke-linejoin="round"/>')
        if st in ("xor", "xnor"):
            # Proper IEEE double-curved input arc offset left by 7px
            xo = x1 - 7.0
            out.append(
                f'<path d="M {_fmt(xo)} {_fmt(y1)} Q {_fmt(xo + 16.0)} {_fmt(cy)} {_fmt(xo)} {_fmt(y2)}" '
                f'fill="none" stroke="{stroke}" stroke-width="2.0" stroke-linecap="round"/>'
            )
        if st in ("nor", "xnor"):
            out.append(f'<circle cx="{_fmt(x2 + BUBBLE_R)}" cy="{_fmt(cy)}" r="{_fmt(BUBBLE_R)}" fill="{body_fill}" stroke="{stroke}" stroke-width="1.9"/>')
        if node.output_type == "open_drain":
            out.append(_render_open_drain_marker(x2 - 18.0, cy, stroke))
        sym_txt = "=1" if st in ("xor", "xnor") else "≥1"
        out.append(f'<text x="{_fmt(cx - 2)}" y="{_fmt(cy + 4)}" text-anchor="middle" font-size="11" font-weight="700" fill="{muted}">{sym_txt}</text>')
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y1 - 6)}" text-anchor="middle" font-size="12" font-weight="700" fill="{text_col}">{_esc(node.node_id)}</text>')
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y2 + 13)}" text-anchor="middle" font-size="11" fill="{muted}">{_esc(node.chip)}</text>')

    # ---- IEEE NOT Inverter ----
    elif st == "not":
        out.append(
            f'<polygon points="{_fmt(x1)},{_fmt(y1)} {_fmt(x2)},{_fmt(cy)} {_fmt(x1)},{_fmt(y2)}" '
            f'fill="{body_fill}" stroke="{stroke}" stroke-width="2.0" stroke-linejoin="round"/>'
        )
        out.append(f'<circle cx="{_fmt(x2 + BUBBLE_R)}" cy="{_fmt(cy)}" r="{_fmt(BUBBLE_R)}" fill="{body_fill}" stroke="{stroke}" stroke-width="1.9"/>')
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y1 - 6)}" text-anchor="middle" font-size="12" font-weight="700" fill="{text_col}">{_esc(node.node_id)}</text>')
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y2 + 13)}" text-anchor="middle" font-size="11" fill="{muted}">{_esc(node.chip)}</text>')

    # ---- IEEE 3-State Buffer ----
    elif st in ("buf", "tri_buf_l", "tri_buf_h"):
        out.append(
            f'<polygon points="{_fmt(x1)},{_fmt(y1)} {_fmt(x2)},{_fmt(cy)} {_fmt(x1)},{_fmt(y2)}" '
            f'fill="{body_fill}" stroke="{stroke}" stroke-width="2.0" stroke-linejoin="round"/>'
        )
        # Bubble drawn on enable pin loop below
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y2 + 13)}" text-anchor="middle" font-size="11" fill="{muted}">{_esc(node.node_id)} { _esc(node.chip)}</text>')

    # ---- D Flip-Flop (74HC74) ----
    elif st == "dff":
        out.append(f'<rect x="{_fmt(x1)}" y="{_fmt(y1)}" width="{_fmt(bw)}" height="{_fmt(bh)}" rx="4" fill="{ic_fill}" stroke="{stroke}" stroke-width="2.0"/>')
        # Clean top header strip holding BOTH component id and optional label (zero collision with PRE_N!)
        hdr_h = 34.0 if node.label else 24.0
        out.append(f'<rect x="{_fmt(x1 + 1)}" y="{_fmt(y1 + 1)}" width="{_fmt(bw - 2)}" height="{_fmt(hdr_h)}" rx="3" fill="{palette["ic_header"]}"/>')
        out.append(f'<line x1="{_fmt(x1)}" y1="{_fmt(y1 + hdr_h + 1)}" x2="{_fmt(x2)}" y2="{_fmt(y1 + hdr_h + 1)}" stroke="{palette["border"]}" stroke-width="1.0"/>')
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y1 + 15)}" text-anchor="middle" font-size="12" font-weight="700" fill="{text_col}">{_esc(node.node_id)}</text>')
        if node.label:
            out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y1 + 29)}" text-anchor="middle" font-size="11" fill="{muted}">{_esc(node.label)}</text>')
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(cy + 14)}" text-anchor="middle" font-size="11" font-weight="700" fill="{muted}">{_esc(node.chip)}</text>')
        # Draw internal pin labels & clock chevron & bubbles
        for p in node.pins.values():
            ax, ay = cx + p.anchor_x, cy + p.anchor_y
            if p.side == "left":
                if p.is_clock:
                    out.append(
                        f'<polyline points="{_fmt(x1)},{_fmt(ay - 6.5)} {_fmt(x1 + 9)},{_fmt(ay)} {_fmt(x1)},{_fmt(ay + 6.5)}" '
                        f'fill="none" stroke="{stroke}" stroke-width="1.6"/>'
                    )
                    out.extend(_render_pin_label_with_overline(x1 + 13.0, ay + 4.0, "CLK", False, "start", text_col, 11.5))
                else:
                    out.extend(_render_pin_label_with_overline(x1 + 7.0, ay + 4.0, p.display, p.needs_overline, "start", text_col, 12.0))
            elif p.side == "right":
                if p.active == "low":
                    out.append(f'<circle cx="{_fmt(x2 + BUBBLE_R)}" cy="{_fmt(ay)}" r="{_fmt(BUBBLE_R)}" fill="{body_fill}" stroke="{stroke}" stroke-width="1.8"/>')
                out.extend(_render_pin_label_with_overline(x2 - 7.0, ay + 4.0, p.display, p.needs_overline, "end", text_col, 12.0))
            elif p.side == "top":
                if p.active == "low":
                    out.append(f'<circle cx="{_fmt(ax)}" cy="{_fmt(y1 - BUBBLE_R)}" r="{_fmt(BUBBLE_R)}" fill="{body_fill}" stroke="{stroke}" stroke-width="1.8"/>')
                out.extend(_render_pin_label_with_overline(ax, y1 + hdr_h + 15.0, p.display, p.needs_overline, "middle", text_col, 11.0))
            elif p.side == "bottom":
                if p.active == "low":
                    out.append(f'<circle cx="{_fmt(ax)}" cy="{_fmt(y2 + BUBBLE_R)}" r="{_fmt(BUBBLE_R)}" fill="{body_fill}" stroke="{stroke}" stroke-width="1.8"/>')
                out.extend(_render_pin_label_with_overline(ax, y2 - 8.0, p.display, p.needs_overline, "middle", text_col, 11.0))

    # ---- LED Diode Symbol with Light Arrows ----
    elif st == "led":
        lcol = _infer_led_color(node.value or node.label)
        # Anode triangle pointing right + cathode bar
        out.append(
            f'<polygon points="{_fmt(x1 + 6)},{_fmt(cy - 11)} {_fmt(x2 - 12)},{_fmt(cy)} {_fmt(x1 + 6)},{_fmt(cy + 11)}" '
            f'fill="{lcol}" fill-opacity="0.22" stroke="{lcol}" stroke-width="2.0" stroke-linejoin="round"/>'
        )
        out.append(f'<line x1="{_fmt(x2 - 12)}" y1="{_fmt(cy - 11)}" x2="{_fmt(x2 - 12)}" y2="{_fmt(cy + 11)}" stroke="{lcol}" stroke-width="2.4"/>')
        out.append(f'<line x1="{_fmt(x1)}" y1="{_fmt(cy)}" x2="{_fmt(x1 + 6)}" y2="{_fmt(cy)}" stroke="{stroke}" stroke-width="1.8"/>')
        out.append(f'<line x1="{_fmt(x2 - 12)}" y1="{_fmt(cy)}" x2="{_fmt(x2)}" y2="{_fmt(cy)}" stroke="{stroke}" stroke-width="1.8"/>')
        # Two crisp light-emission arrows pointing upper-right
        for dx in (-2.0, 6.0):
            ax1, ay1 = cx + dx, cy - 11.0
            ax2, ay2 = ax1 + 9.0, ay1 - 9.0
            out.append(f'<line x1="{_fmt(ax1)}" y1="{_fmt(ay1)}" x2="{_fmt(ax2)}" y2="{_fmt(ay2)}" stroke="{lcol}" stroke-width="1.5"/>')
            out.append(
                f'<polygon points="{_fmt(ax2)},{_fmt(ay2)} {_fmt(ax2 - 4.5)},{_fmt(ay2 + 1.0)} {_fmt(ax2 - 1.0)},{_fmt(ay2 + 4.5)}" '
                f'fill="{lcol}"/>'
            )
        lbl = node.label or node.node_id
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y2 + 12)}" text-anchor="middle" font-size="11.5" font-weight="600" fill="{text_col}">{_esc(lbl)}</text>')

    # ---- IEEE Zigzag Resistor ----
    elif st == "res":
        pts = [
            (x1, cy), (x1 + 6, cy),
            (x1 + 9.5, cy - 8), (x1 + 16.5, cy + 8),
            (x1 + 23.5, cy - 8), (x1 + 30.5, cy + 8),
            (x1 + 37.5, cy - 8), (x1 + 41.0, cy), (x2, cy),
        ]
        pstr = " ".join(f"{_fmt(px)},{_fmt(py)}" for px, py in pts)
        out.append(f'<polyline points="{pstr}" fill="none" stroke="{stroke}" stroke-width="2.0" stroke-linejoin="round"/>')
        lbl = node.node_id + (f" {node.value}" if node.value else "")
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(cy - 12)}" text-anchor="middle" font-size="11.5" font-weight="600" fill="{text_col}">{_esc(lbl)}</text>')

    # ---- 7-Segment Display Block ----
    elif st == "seg7":
        out.append(f'<rect x="{_fmt(x1)}" y="{_fmt(y1)}" width="{_fmt(bw)}" height="{_fmt(bh)}" rx="6" fill="{palette["ic_fill"]}" stroke="{stroke}" stroke-width="2.0"/>')
        # Inner dark LED display bezel on right half
        bx, by, bdw, bdh = cx - 4.0, cy - 44.0, 46.0, 80.0
        out.append(f'<rect x="{_fmt(bx)}" y="{_fmt(by)}" width="{_fmt(bdw)}" height="{_fmt(bdh)}" rx="4" fill="{palette["seg7_bg"]}"/>')
        sc = palette["seg7_on"]
        # Miniature 8-segment figure
        segs_draw = [
            (bx + 11, by + 10, bx + 33, by + 10),  # a
            (bx + 35, by + 13, bx + 33, by + 37),  # b
            (bx + 33, by + 43, bx + 31, by + 67),  # c
            (bx + 9, by + 70, bx + 29, by + 70),   # d
            (bx + 8, by + 43, bx + 7, by + 67),    # e
            (bx + 10, by + 13, bx + 9, by + 37),   # f
            (bx + 11, by + 40, bx + 31, by + 40),  # g
        ]
        for sx1, sy1, sx2, sy2 in segs_draw:
            out.append(f'<line x1="{_fmt(sx1)}" y1="{_fmt(sy1)}" x2="{_fmt(sx2)}" y2="{_fmt(sy2)}" stroke="{sc}" stroke-width="3.6" stroke-linecap="round"/>')
        out.append(f'<circle cx="{_fmt(bx + 39)}" cy="{_fmt(by + 70)}" r="2.6" fill="{sc}"/>')
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y1 + 18)}" text-anchor="middle" font-size="12" font-weight="700" fill="{text_col}">{_esc(node.node_id)}</text>')
        out.append(f'<text x="{_fmt(cx + 18)}" y="{_fmt(by + bdh + 16)}" text-anchor="middle" font-size="11" fill="{muted}">{_esc(node.chip)}</text>')
        for p in node.pins.values():
            ay = cy + p.anchor_y
            if p.side == "left":
                out.append(f'<text x="{_fmt(x1 + 7)}" y="{_fmt(ay + 4)}" text-anchor="start" font-size="12" font-weight="600" fill="{text_col}">{_esc(p.name)}</text>')
            elif p.side == "bottom":
                out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y2 - 7)}" text-anchor="middle" font-size="11" font-weight="600" fill="{text_col}">{_esc(p.name)}</text>')
            elif p.side == "top":
                out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y1 + 34)}" text-anchor="middle" font-size="11" font-weight="600" fill="{text_col}">{_esc(p.name)}</text>')

    # ---- Switch Symbol ----
    elif st == "sw":
        is_two_pin = len(node.pins) >= 2
        out.append(f'<rect x="{_fmt(x1)}" y="{_fmt(y1)}" width="{_fmt(bw)}" height="{_fmt(bh)}" rx="5" fill="{ic_fill}" stroke="{stroke}" stroke-width="1.6"/>')
        if is_two_pin:
            out.append(f'<line x1="{_fmt(x1)}" y1="{_fmt(cy)}" x2="{_fmt(x1 + 11)}" y2="{_fmt(cy)}" stroke="{stroke}" stroke-width="1.7"/>')
            out.append(f'<line x1="{_fmt(x2 - 11)}" y1="{_fmt(cy)}" x2="{_fmt(x2)}" y2="{_fmt(cy)}" stroke="{stroke}" stroke-width="1.7"/>')
            out.append(f'<circle cx="{_fmt(x1 + 13)}" cy="{_fmt(cy)}" r="2.8" fill="{body_fill}" stroke="{stroke}" stroke-width="1.6"/>')
            out.append(f'<circle cx="{_fmt(x2 - 13)}" cy="{_fmt(cy)}" r="2.8" fill="{body_fill}" stroke="{stroke}" stroke-width="1.6"/>')
            out.append(f'<line x1="{_fmt(x1 + 15.5)}" y1="{_fmt(cy - 1)}" x2="{_fmt(x2 - 14)}" y2="{_fmt(cy - 9)}" stroke="{stroke}" stroke-width="2.0" stroke-linecap="round"/>')
        else:
            # Single-output SPDT logic level switch module (internal H=1 / L=0 rails -> OUT pole)
            vcc_c = palette["vcc"]
            gnd_c = palette["gnd"]
            out.append(f'<text x="{_fmt(x1 + 8.5)}" y="{_fmt(cy - 5.5)}" text-anchor="middle" font-size="9.5" font-weight="700" fill="{vcc_c}">1</text>')
            out.append(f'<text x="{_fmt(x1 + 8.5)}" y="{_fmt(cy + 12.0)}" text-anchor="middle" font-size="9.5" font-weight="700" fill="{gnd_c}">0</text>')
            out.append(f'<circle cx="{_fmt(x1 + 18)}" cy="{_fmt(cy - 8.5)}" r="2.6" fill="{vcc_c}" stroke="{vcc_c}" stroke-width="1.2"/>')
            out.append(f'<circle cx="{_fmt(x1 + 18)}" cy="{_fmt(cy + 8.5)}" r="2.6" fill="{body_fill}" stroke="{gnd_c}" stroke-width="1.5"/>')
            out.append(f'<line x1="{_fmt(x2 - 11)}" y1="{_fmt(cy)}" x2="{_fmt(x2)}" y2="{_fmt(cy)}" stroke="{stroke}" stroke-width="1.8"/>')
            out.append(f'<line x1="{_fmt(x2 - 14)}" y1="{_fmt(cy)}" x2="{_fmt(x1 + 20.5)}" y2="{_fmt(cy - 7.5)}" stroke="{stroke}" stroke-width="2.0" stroke-linecap="round"/>')
            out.append(f'<circle cx="{_fmt(x2 - 14)}" cy="{_fmt(cy)}" r="2.8" fill="{body_fill}" stroke="{stroke}" stroke-width="1.7"/>')
        lbl = f"{node.node_id}({node.label})" if (node.label and node.label != node.node_id) else node.node_id
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y1 - 5)}" text-anchor="middle" font-size="11.5" font-weight="700" fill="{text_col}">{_esc(lbl)}</text>')

    # ---- Pull-up Compact Symbol (VCC T-bar + zigzag resistor, pin 1 bottom) ----
    elif st == "pullup":
        pts = [
            (cx, y1), (cx, y1 + 8),
            (cx - 5, y1 + 11.5), (cx + 5, y1 + 18.5),
            (cx - 5, y1 + 25.5), (cx + 5, y1 + 32.5),
            (cx, y1 + 36), (cx, y2),
        ]
        pstr = " ".join(f"{_fmt(px)},{_fmt(py)}" for px, py in pts)
        out.append(f'<polyline points="{pstr}" fill="none" stroke="{palette["vcc"]}" stroke-width="1.8"/>')
        out.append(f'<line x1="{_fmt(cx - 7)}" y1="{_fmt(y1)}" x2="{_fmt(cx + 7)}" y2="{_fmt(y1)}" stroke="{palette["vcc"]}" stroke-width="2.2"/>')
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y1 - 5)}" text-anchor="middle" font-size="11" font-weight="700" fill="{palette["vcc"]}">+5V</text>')
        lbl_str = f"{node.node_id} {node.value or '10kΩ'}".strip()
        out.append(f'<text x="{_fmt(cx + 10)}" y="{_fmt(cy + 4)}" text-anchor="start" font-size="11" font-weight="600" fill="{muted}">{_esc(lbl_str)}</text>')

    # ---- Generic / MSI IC Box & CD4007 MOSFET Array ----
    else:
        hdr_h = 38.0 if node.label else 26.0
        out.append(f'<rect x="{_fmt(x1)}" y="{_fmt(y1)}" width="{_fmt(bw)}" height="{_fmt(bh)}" rx="4" fill="{ic_fill}" stroke="{stroke}" stroke-width="2.0"/>')
        out.append(f'<rect x="{_fmt(x1 + 1)}" y="{_fmt(y1 + 1)}" width="{_fmt(bw - 2)}" height="{_fmt(hdr_h - 1)}" rx="3" fill="{palette["ic_header"]}"/>')
        out.append(f'<line x1="{_fmt(x1)}" y1="{_fmt(y1 + hdr_h)}" x2="{_fmt(x2)}" y2="{_fmt(y1 + hdr_h)}" stroke="{palette["border"]}" stroke-width="1.2"/>')
        title_str = f"{node.node_id}: {node.chip}"
        out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y1 + 16)}" text-anchor="middle" font-size="12" font-weight="700" fill="{text_col}">{_esc(title_str)}</text>')
        if node.label:
            out.append(f'<text x="{_fmt(cx)}" y="{_fmt(y1 + 31)}" text-anchor="middle" font-size="11" fill="{muted}">{_esc(node.label)}</text>')

        for p in node.pins.values():
            ax, ay = cx + p.anchor_x, cy + p.anchor_y
            if p.side == "left":
                if p.is_clock:
                    out.append(
                        f'<polyline points="{_fmt(x1)},{_fmt(ay - 6)} {_fmt(x1 + 8)},{_fmt(ay)} {_fmt(x1)},{_fmt(ay + 6)}" '
                        f'fill="none" stroke="{stroke}" stroke-width="1.6"/>'
                    )
                    out.extend(_render_pin_label_with_overline(x1 + 12.0, ay + 4.0, p.display, p.needs_overline, "start", text_col, 11.5))
                else:
                    if p.active == "low":
                        out.append(f'<circle cx="{_fmt(x1 - BUBBLE_R)}" cy="{_fmt(ay)}" r="{_fmt(BUBBLE_R)}" fill="{body_fill}" stroke="{stroke}" stroke-width="1.6"/>')
                    out.extend(_render_pin_label_with_overline(x1 + 7.0, ay + 4.0, p.display, p.needs_overline, "start", text_col, 11.5))
            elif p.side == "right":
                if p.active == "low":
                    out.append(f'<circle cx="{_fmt(x2 + BUBBLE_R)}" cy="{_fmt(ay)}" r="{_fmt(BUBBLE_R)}" fill="{body_fill}" stroke="{stroke}" stroke-width="1.6"/>')
                if p.is_od:
                    out.append(_render_open_drain_marker(x2 - 28.0, ay, stroke))
                elif p.is_tristate:
                    out.append(_render_tristate_marker(x2 - 26.0, ay, stroke))
                out.extend(_render_pin_label_with_overline(x2 - 7.0, ay + 4.0, p.display, p.needs_overline, "end", text_col, 11.5))
            elif p.side == "top":
                if p.active == "low":
                    out.append(f'<circle cx="{_fmt(ax)}" cy="{_fmt(y1 - BUBBLE_R)}" r="{_fmt(BUBBLE_R)}" fill="{body_fill}" stroke="{stroke}" stroke-width="1.6"/>')
                out.extend(_render_pin_label_with_overline(ax, y1 + hdr_h + 15.0, p.display, p.needs_overline, "middle", text_col, 11.0))
            elif p.side == "bottom":
                if p.is_clock:
                    out.append(
                        f'<polyline points="{_fmt(ax - 6)},{_fmt(y2)} {_fmt(ax)},{_fmt(y2 - 8)} {_fmt(ax + 6)},{_fmt(y2)}" '
                        f'fill="none" stroke="{stroke}" stroke-width="1.6"/>'
                    )
                    out.extend(_render_pin_label_with_overline(ax, y2 - 12.0, p.display, p.needs_overline, "middle", text_col, 11.0))
                else:
                    if p.active == "low":
                        out.append(f'<circle cx="{_fmt(ax)}" cy="{_fmt(y2 + BUBBLE_R)}" r="{_fmt(BUBBLE_R)}" fill="{body_fill}" stroke="{stroke}" stroke-width="1.6"/>')
                    out.extend(_render_pin_label_with_overline(ax, y2 - 8.0, p.display, p.needs_overline, "middle", text_col, 11.0))

    # ---- Draw all lead stubs & exact physical DIP pin numbers OUTSIDE the body ----
    for p in node.pins.values():
        ax, ay = cx + p.anchor_x, cy + p.anchor_y
        wx, wy = p.world_x, p.world_y
        if math.hypot(wx - ax, wy - ay) > 0.25:
            out.append(f'<line x1="{_fmt(ax)}" y1="{_fmt(ay)}" x2="{_fmt(wx)}" y2="{_fmt(wy)}" stroke="{stroke}" stroke-width="1.7"/>')
        # For 3-state buffer enable bubble
        if st == "tri_buf_l" and p.side in ("top", "bottom") and p.active == "low":
            by_bub = ay + (BUBBLE_R if p.side == "top" else -BUBBLE_R)
            out.append(f'<circle cx="{_fmt(ax)}" cy="{_fmt(by_bub)}" r="{_fmt(BUBBLE_R)}" fill="{body_fill}" stroke="{stroke}" stroke-width="1.7"/>')

        # Physical DIP pin number outside box (skip peripherals & unknown '?')
        show_pin = bool(p.phys_pin) and p.phys_pin != "?" and node.category != "peripheral"
        if show_pin:
            if p.side == "left":
                out.append(f'<text x="{_fmt(wx + 2.0)}" y="{_fmt(wy - 4.0)}" text-anchor="start" font-size="11" fill="{pnum_col}">{_esc(p.phys_pin)}</text>')
            elif p.side == "right":
                out.append(f'<text x="{_fmt(wx - 2.0)}" y="{_fmt(wy - 4.0)}" text-anchor="end" font-size="11" fill="{pnum_col}">{_esc(p.phys_pin)}</text>')
            elif p.side == "top":
                out.append(f'<text x="{_fmt(ax + 5.0)}" y="{_fmt(wy + 12.0)}" text-anchor="start" font-size="11" fill="{pnum_col}">{_esc(p.phys_pin)}</text>')
            elif p.side == "bottom":
                out.append(f'<text x="{_fmt(ax + 5.0)}" y="{_fmt(wy - 4.0)}" text-anchor="start" font-size="11" fill="{pnum_col}">{_esc(p.phys_pin)}</text>')

    out.append("</g>")
    return out


# ---------------------------------------------------------------------------
# Public API 1: render_schematic_svg
# ---------------------------------------------------------------------------

def render_schematic_svg(
    netlist: dict[str, Any],
    erc_result: dict[str, Any] | None = None,
    theme: str = "light",
) -> str:
    """Render a complete, standalone, XML-valid IEEE/ANSI digital logic schematic SVG."""
    palette = _THEMES.get((theme or "light").lower(), _THEMES["light"])
    title = str(netlist.get("title") or "数字逻辑电路原理图")
    desc = str(netlist.get("description") or "")

    nodes, signal_nets, power_pins, bom = _build_scene(netlist)
    if not nodes:
        return _render_empty_svg("空网表 — 无可渲染器件", palette)

    columns = _assign_columns_and_rows(nodes, signal_nets)
    segments, junctions, net_labels, _cx1, _cy1, content_x2, content_y2 = _route_schematic(
        columns, nodes, signal_nets, power_pins, palette
    )

    # Calculate footer height dynamically to accommodate all BOM entries cleanly
    bom_rows = max(1, math.ceil(len(bom) / 2)) if bom else 1
    erc_msgs = []
    erc_state = "none"
    if erc_result is not None:
        errs = list(erc_result.get("errors") or [])
        warns = list(erc_result.get("warnings") or [])
        if not erc_result.get("ok", True) or errs:
            erc_state = "fail"
            erc_msgs = errs[:2]
        elif warns:
            erc_state = "warn"
            erc_msgs = warns[:2]
        else:
            erc_state = "pass"

    footer_h = 46.0 + bom_rows * 20.0 + (22.0 if erc_msgs else 0.0) + 18.0
    width = max(860.0, content_x2 + 24.0)
    height = content_y2 + 26.0 + footer_h

    # Ensure extra room for wide title/subtitle
    title_w = _text_width_est(title, 18.0) + 220.0
    if title_w > width:
        width = title_w

    svg: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_fmt(width)} {_fmt(height)}" '
        f'width="{_fmt(width)}" height="{_fmt(height)}" '
        f'font-family="{_esc(FONT_FAMILY)}">',
        "<defs>",
        f'<pattern id="dot-grid" width="24" height="24" patternUnits="userSpaceOnUse">'
        f'<circle cx="12" cy="12" r="0.9" fill="{palette["grid"]}"/>'
        f'</pattern>',
        "</defs>",
        # Canvas background & subtle engineering dot grid
        f'<rect width="100%" height="100%" fill="{palette["bg"]}"/>',
        f'<rect width="100%" height="100%" fill="url(#dot-grid)"/>',
        # Outer thin border frame
        f'<rect x="10" y="10" width="{_fmt(width - 20)}" height="{_fmt(height - 20)}" rx="6" fill="none" stroke="{palette["border"]}" stroke-width="1.4"/>',
    ]

    # ---- Header ----
    svg.append('<g id="header">')
    svg.append(f'<text x="28" y="34" font-size="18" font-weight="700" fill="{palette["text"]}">{_esc(title)}</text>')
    if desc:
        short_desc = desc if len(desc) <= 95 else (desc[:92] + "...")
        svg.append(f'<text x="28" y="53" font-size="12" fill="{palette["text_muted"]}">{_esc(short_desc)}</text>')

    # ERC Badge in top-right corner
    if erc_state != "none":
        errs_n = len((erc_result or {}).get("errors") or [])
        warns_n = len((erc_result or {}).get("warnings") or [])
        if erc_state == "pass":
            b_bg, b_fg, b_txt = palette["badge_pass_bg"], palette["badge_pass_fg"], "ERC PASS"
        elif erc_state == "warn":
            b_bg, b_fg, b_txt = palette["badge_warn_bg"], palette["badge_warn_fg"], f"ERC WARN ({warns_n})"
        else:
            b_bg, b_fg, b_txt = palette["badge_fail_bg"], palette["badge_fail_fg"], f"ERC FAIL ({errs_n})"
        bw = max(92.0, _text_width_est(b_txt, 12.0) + 22.0)
        bx = width - 26.0 - bw
        svg.append(f'<rect x="{_fmt(bx)}" y="18" width="{_fmt(bw)}" height="26" rx="13" fill="{b_bg}" stroke="{b_fg}" stroke-width="1.1"/>')
        svg.append(f'<text x="{_fmt(bx + bw / 2)}" y="35.5" text-anchor="middle" font-size="12" font-weight="700" fill="{b_fg}">{_esc(b_txt)}</text>')

    svg.append(f'<line x1="22" y1="{_fmt(HEADER_H - 4)}" x2="{_fmt(width - 22)}" y2="{_fmt(HEADER_H - 4)}" stroke="{palette["border"]}" stroke-width="1.0"/>')
    svg.append("</g>")

    # ---- Wires (vertical first, then horizontal with jump arcs, dots, net labels) ----
    svg.extend(_render_wires_with_jumps(segments, junctions, net_labels, palette))

    # ---- Power Symbols (+5V T-bar & GND Earth) grouped cleanly per IC side ----
    svg.append('<g id="power-symbols">')
    svg.extend(_render_power_groups(power_pins, palette))
    svg.append("</g>")

    # ---- Components & Port Flags ----
    svg.append('<g id="components">')
    for col_nodes in columns:
        for node in col_nodes:
            svg.extend(_render_node(node, palette))
    svg.append("</g>")

    # ---- Footer Summary Box (BOM + Power Pins + Decoupling Cap + Legend) ----
    fy = content_y2 + 14.0
    svg.append('<g id="footer">')
    svg.append(f'<rect x="22" y="{_fmt(fy)}" width="{_fmt(width - 44)}" height="{_fmt(footer_h)}" rx="5" fill="{palette["surface"]}" stroke="{palette["border"]}" stroke-width="1.2"/>')
    svg.append(f'<text x="36" y="{_fmt(fy + 20)}" font-size="12" font-weight="700" fill="{palette["text"]}">器件封装与电源引脚清单 (BOM)</text>')

    # Mini Legend on right side of footer header
    lx = width - 360.0
    if lx > 300.0:
        ly = fy + 16.0
        # +5V icon
        svg.append(f'<line x1="{_fmt(lx)}" y1="{_fmt(ly - 4)}" x2="{_fmt(lx + 10)}" y2="{_fmt(ly - 4)}" stroke="{palette["vcc"]}" stroke-width="2"/>')
        svg.append(f'<text x="{_fmt(lx + 15)}" y="{_fmt(ly + 3)}" font-size="11" fill="{palette["text_muted"]}">+5V(VCC)</text>')
        # GND icon
        gx = lx + 80.0
        svg.append(f'<line x1="{_fmt(gx)}" y1="{_fmt(ly - 2)}" x2="{_fmt(gx + 10)}" y2="{_fmt(ly - 2)}" stroke="{palette["gnd"]}" stroke-width="1.8"/>')
        svg.append(f'<line x1="{_fmt(gx + 2)}" y1="{_fmt(ly + 1)}" x2="{_fmt(gx + 8)}" y2="{_fmt(ly + 1)}" stroke="{palette["gnd"]}" stroke-width="1.4"/>')
        svg.append(f'<text x="{_fmt(gx + 15)}" y="{_fmt(ly + 3)}" font-size="11" fill="{palette["text_muted"]}">GND</text>')
        # Junction dot icon
        dx = lx + 132.0
        svg.append(f'<circle cx="{_fmt(dx + 4)}" cy="{_fmt(ly - 1)}" r="3.2" fill="{palette["wires"][0]}"/>')
        svg.append(f'<text x="{_fmt(dx + 12)}" y="{_fmt(ly + 3)}" font-size="11" fill="{palette["text_muted"]}">电气节点</text>')
        # Jump arc icon
        jx = lx + 206.0
        svg.append(f'<path d="M {_fmt(jx)} {_fmt(ly)} L {_fmt(jx + 4)} {_fmt(ly)} A 4 4 0 0 1 {_fmt(jx + 12)} {_fmt(ly)} L {_fmt(jx + 16)} {_fmt(ly)}" fill="none" stroke="{palette["wires"][1]}" stroke-width="1.6"/>')
        svg.append(f'<text x="{_fmt(jx + 21)}" y="{_fmt(ly + 3)}" font-size="11" fill="{palette["text_muted"]}">跨线不相连</text>')

    col_w = (width - 72.0) / 2.0
    if bom:
        for i, item in enumerate(bom):
            r = i // 2
            c = i % 2
            bx = 36.0 + c * col_w
            by = fy + 40.0 + r * 20.0
            pin_info = f"DIP-{item['pins']}" if item["pins"] else "IC"
            pwr_info = f"VCC={item['vcc']}, GND={item['gnd']}" if (item["vcc"] and item["gnd"]) else "—"
            units_str = "/".join(item["units"])
            line = f"{item['pkg']}: {item['chip']} ({pin_info} | {pwr_info}) [{units_str}]"
            svg.append(f'<text x="{_fmt(bx)}" y="{_fmt(by)}" font-size="11.5" fill="{palette["text_muted"]}">{_esc(line)}</text>')
    else:
        svg.append(f'<text x="36" y="{_fmt(fy + 40)}" font-size="11.5" fill="{palette["text_muted"]}">无物理 IC 封装 (纯外设/端口电路)</text>')

    note_y = fy + 44.0 + bom_rows * 20.0
    svg.append(
        f'<text x="36" y="{_fmt(note_y)}" font-size="11.5" fill="{palette["text_muted"]}">'
        f'去耦建议: 每个 IC 电源引脚 (VCC-GND) 就近并联 0.1μF (104) 陶瓷去耦电容 · 悬空多余 CMOS 输入端须接 VCC 或 GND'
        f'</text>'
    )
    if erc_msgs:
        msg_col = palette["badge_fail_fg"] if erc_state == "fail" else palette["badge_warn_fg"]
        joined = " | ".join(str(m)[:80] for m in erc_msgs)
        svg.append(f'<text x="36" y="{_fmt(note_y + 18)}" font-size="11.5" font-weight="600" fill="{msg_col}">ERC: {_esc(joined)}</text>')
    svg.append("</g>")

    svg.append("</svg>")
    return "\n".join(svg)


def _render_empty_svg(msg: str, palette: dict[str, Any]) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 180" width="600" height="180" '
        f'font-family="{_esc(FONT_FAMILY)}">'
        f'<rect width="100%" height="100%" fill="{palette["bg"]}"/>'
        f'<rect x="12" y="12" width="576" height="156" rx="8" fill="{palette["surface"]}" stroke="{palette["border"]}" stroke-width="1.5"/>'
        f'<text x="300" y="96" text-anchor="middle" font-size="14" font-weight="600" fill="{palette["text_muted"]}">{_esc(msg)}</text>'
        f'</svg>'
    )


# ---------------------------------------------------------------------------
# Public API 2: render_waveform_svg
# ---------------------------------------------------------------------------

def _norm_wave_val(v: Any) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        if math.isnan(float(v)):
            return "X"
        return "1" if int(v) != 0 else "0"
    s = str(v).strip().upper()
    if s in ("1", "H", "HIGH", "TRUE"):
        return "1"
    if s in ("0", "L", "LOW", "FALSE"):
        return "0"
    if s in ("Z", "HZ", "HIZ", "HI-Z"):
        return "Z"
    return "X"


def render_waveform_svg(
    waveform: dict[str, list[Any]],
    title: str = "时序仿真波形",
    theme: str = "light",
    meta: dict[str, Any] | None = None,
) -> str:
    """Render a crisp digital timing diagram SVG supporting 0 / 1 / Z / X states."""
    palette = _THEMES.get((theme or "light").lower(), _THEMES["light"])

    # Normalize signals
    items: list[tuple[str, list[str]]] = []
    for k, vals in (waveform or {}).items():
        if isinstance(vals, str):
            norm_vals = [_norm_wave_val(ch) for ch in vals]
        else:
            norm_vals = [_norm_wave_val(v) for v in (vals or [])]
        if norm_vals:
            items.append((str(k), norm_vals))

    if not items:
        return _render_empty_svg("暂无仿真波形数据", palette)

    n_cycles = max(len(v) for _, v in items)
    if meta and isinstance(meta, dict) and meta.get("cycles") is not None:
        cyc = meta.get("cycles")
        rst_cyc = meta.get("reset_cycles")
        if rst_cyc:
            summary_txt = f"{cyc} 运行周期 + {rst_cyc} 复位周期 · {n_cycles} 采样点 · {len(items)} 路信号"
        else:
            summary_txt = f"{cyc} 运行周期 · {n_cycles} 采样点 · {len(items)} 路信号"
    else:
        summary_txt = f"共 {n_cycles} 个采样点 · {len(items)} 路信号"

    legend_txt = "图例: 蓝=时钟(CLK) · 红=复位/预置 · 绿=输出 · 橙=输入/控制 · 虚线Z=高阻 · 红叉X=不定态"

    max_lbl_w = max(_text_width_est(k, 12.5) for k, _ in items)
    label_col_w = max(108.0, max_lbl_w + 32.0)
    cell_w = 46.0 if n_cycles <= 16 else (34.0 if n_cycles <= 28 else 24.0)
    row_h = 48.0
    wave_amp = 24.0
    header_h = 66.0
    footer_pad = 30.0
    right_pad = 32.0

    grid_x0 = label_col_w
    grid_w = n_cycles * cell_w
    min_hdr_w = 24.0 + _text_width_est(title, 16.0) + 32.0 + _text_width_est(summary_txt, 11.5) + 24.0
    min_leg_w = 24.0 + _text_width_est(legend_txt, 11.0) + 24.0
    width = max(grid_x0 + grid_w + right_pad, min_hdr_w, min_leg_w)
    height = header_h + len(items) * row_h + footer_pad

    svg: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_fmt(width)} {_fmt(height)}" '
        f'width="{_fmt(width)}" height="{_fmt(height)}" font-family="{_esc(FONT_FAMILY)}">',
        f'<rect width="100%" height="100%" fill="{palette["bg"]}"/>',
        f'<rect x="8" y="8" width="{_fmt(width - 16)}" height="{_fmt(height - 16)}" rx="6" fill="none" stroke="{palette["border"]}" stroke-width="1.3"/>',
        f'<text x="24" y="34" font-size="16" font-weight="700" fill="{palette["text"]}">{_esc(title)}</text>',
        f'<text x="{_fmt(width - 24)}" y="34" text-anchor="end" font-size="11.5" fill="{palette["text_muted"]}">{_esc(summary_txt)}</text>',
    ]

    # Alternating cycle stripes & vertical dashed grid lines & cycle numbers
    svg.append('<g id="wave-grid">')
    for c in range(n_cycles):
        cx = grid_x0 + c * cell_w
        if c % 2 == 1:
            svg.append(
                f'<rect x="{_fmt(cx)}" y="{_fmt(header_h - 4)}" width="{_fmt(cell_w)}" '
                f'height="{_fmt(len(items) * row_h + 4)}" fill="{palette["wave_stripe"]}"/>'
            )
        svg.append(
            f'<line x1="{_fmt(cx)}" y1="{_fmt(header_h - 4)}" x2="{_fmt(cx)}" y2="{_fmt(header_h + len(items) * row_h)}" '
            f'stroke="{palette["wave_grid"]}" stroke-width="1" stroke-dasharray="3 3"/>'
        )
        svg.append(
            f'<text x="{_fmt(cx + cell_w / 2)}" y="{_fmt(header_h - 12)}" text-anchor="middle" '
            f'font-size="11" font-weight="600" fill="{palette["text_muted"]}">{c}</text>'
        )
    # Final right grid line
    svg.append(
        f'<line x1="{_fmt(grid_x0 + grid_w)}" y1="{_fmt(header_h - 4)}" x2="{_fmt(grid_x0 + grid_w)}" '
        f'y2="{_fmt(header_h + len(items) * row_h)}" stroke="{palette["wave_grid"]}" stroke-width="1"/>'
    )
    svg.append("</g>")

    # Signal rows
    svg.append('<g id="wave-signals">')
    for ri, (sig_name, vals) in enumerate(items):
        ry_top = header_h + ri * row_h
        y_hi = ry_top + 11.0
        y_lo = y_hi + wave_amp
        y_mid = (y_hi + y_lo) / 2.0

        uname = sig_name.upper()
        is_clk = uname in ("CLK", "CP", "CK") or "CLK" in uname
        is_rst = any(k in uname for k in ("RST", "CLR", "PRE", "MR"))
        is_out = uname.startswith(("Q", "Y", "Z", "S", "CO", "RCO", "MAX")) and not is_rst

        if is_clk:
            scol = palette["wave_clk"]
        elif is_rst:
            scol = palette["wave_rst"]
        elif is_out:
            scol = palette["wave_out"]
        else:
            scol = palette["wave_sig"]

        # Row divider
        svg.append(
            f'<line x1="18" y1="{_fmt(ry_top + row_h)}" x2="{_fmt(width - 18)}" y2="{_fmt(ry_top + row_h)}" '
            f'stroke="{palette["border"]}" stroke-width="0.8" stroke-opacity="0.7"/>'
        )
        # Signal label
        svg.append(
            f'<text x="{_fmt(grid_x0 - 14)}" y="{_fmt(y_mid + 4.5)}" text-anchor="end" '
            f'font-size="12.5" font-weight="700" fill="{scol}">{_esc(sig_name)}</text>'
        )

        # Render waveform per cycle
        if is_clk:
            # Show clean square clock pulse per cycle if input looks like all 1s or alternating 0/1
            # If user passes [0, 1, 0, 1] treat each value as half-cycle or full state; detect constant [1,1,1...]
            # as "1 clock pulse per cycle" rising at cycle start!
            all_same = len(set(vals)) == 1
            if all_same:
                d_parts = []
                for c in range(n_cycles):
                    x0 = grid_x0 + c * cell_w
                    xm = x0 + cell_w / 2.0
                    x1 = x0 + cell_w
                    if c == 0:
                        d_parts.append(f"M {_fmt(x0)} {_fmt(y_lo)}")
                    d_parts.append(f"L {_fmt(x0)} {_fmt(y_hi)} L {_fmt(xm)} {_fmt(y_hi)} L {_fmt(xm)} {_fmt(y_lo)} L {_fmt(x1)} {_fmt(y_lo)}")
                    # Rising-edge triangle marker
                    svg.append(f'<polygon points="{_fmt(x0)},{_fmt(y_mid - 3)} {_fmt(x0 - 3.5)},{_fmt(y_mid + 3)} {_fmt(x0 + 3.5)},{_fmt(y_mid + 3)}" fill="{scol}"/>')
                svg.append(f'<path d="{" ".join(d_parts)}" fill="none" stroke="{scol}" stroke-width="2.2" stroke-linejoin="miter"/>')
                continue

        # Standard digital state rendering (0 / 1 / Z / X)
        prev_val: str | None = None
        d_solid: list[str] = []
        for c, v in enumerate(vals):
            x0 = grid_x0 + c * cell_w
            x1 = x0 + cell_w

            if v in ("0", "1"):
                yv = y_hi if v == "1" else y_lo
                if prev_val in ("0", "1") and prev_val != v:
                    # Sharp vertical edge
                    py = y_hi if prev_val == "1" else y_lo
                    d_solid.append(f"L {_fmt(x0)} {_fmt(py)} L {_fmt(x0)} {_fmt(yv)} L {_fmt(x1)} {_fmt(yv)}")
                    if is_clk and v == "1":
                        svg.append(f'<polygon points="{_fmt(x0)},{_fmt(y_mid - 3)} {_fmt(x0 - 3.5)},{_fmt(y_mid + 3)} {_fmt(x0 + 3.5)},{_fmt(y_mid + 3)}" fill="{scol}"/>')
                elif prev_val in ("0", "1"):
                    d_solid.append(f"L {_fmt(x1)} {_fmt(yv)}")
                else:
                    if d_solid:
                        svg.append(f'<path d="{" ".join(d_solid)}" fill="none" stroke="{scol}" stroke-width="2.2"/>')
                        d_solid = []
                    d_solid.append(f"M {_fmt(x0)} {_fmt(yv)} L {_fmt(x1)} {_fmt(yv)}")
                # Subtle value bit inside cell when cell_w >= 28
                if cell_w >= 28:
                    ty = y_lo - 4.0 if v == "1" else y_lo - 4.0
                    svg.append(
                        f'<text x="{_fmt(x0 + cell_w / 2)}" y="{_fmt(y_mid + 3.5)}" text-anchor="middle" '
                        f'font-size="10.5" fill="{palette["text_muted"]}" fill-opacity="0.65">{v}</text>'
                    )
            else:
                if d_solid:
                    svg.append(f'<path d="{" ".join(d_solid)}" fill="none" stroke="{scol}" stroke-width="2.2"/>')
                    d_solid = []
                if v == "Z":
                    # High-impedance dashed midline
                    svg.append(
                        f'<rect x="{_fmt(x0)}" y="{_fmt(y_mid - 5)}" width="{_fmt(cell_w)}" height="10" '
                        f'fill="{palette["wave_z"]}" fill-opacity="0.12"/>'
                    )
                    svg.append(
                        f'<line x1="{_fmt(x0)}" y1="{_fmt(y_mid)}" x2="{_fmt(x1)}" y2="{_fmt(y_mid)}" '
                        f'stroke="{palette["wave_z"]}" stroke-width="2.0" stroke-dasharray="5 3"/>'
                    )
                    if cell_w >= 26:
                        svg.append(f'<text x="{_fmt(x0 + cell_w / 2)}" y="{_fmt(y_mid - 6)}" text-anchor="middle" font-size="10" font-weight="700" fill="{palette["wave_z"]}">Z</text>')
                else:
                    # Unknown 'X' hatched box
                    svg.append(
                        f'<rect x="{_fmt(x0)}" y="{_fmt(y_hi)}" width="{_fmt(cell_w)}" height="{_fmt(wave_amp)}" '
                        f'fill="{palette["wave_x_fill"]}" stroke="{palette["wave_x"]}" stroke-width="1.5"/>'
                    )
                    svg.append(f'<line x1="{_fmt(x0)}" y1="{_fmt(y_lo)}" x2="{_fmt(x1)}" y2="{_fmt(y_hi)}" stroke="{palette["wave_x"]}" stroke-width="1.0" stroke-opacity="0.6"/>')
                    svg.append(f'<line x1="{_fmt(x0)}" y1="{_fmt(y_hi)}" x2="{_fmt(x1)}" y2="{_fmt(y_lo)}" stroke="{palette["wave_x"]}" stroke-width="1.0" stroke-opacity="0.6"/>')
                    if cell_w >= 24:
                        svg.append(f'<text x="{_fmt(x0 + cell_w / 2)}" y="{_fmt(y_mid + 3.5)}" text-anchor="middle" font-size="10.5" font-weight="700" fill="{palette["wave_x"]}">X</text>')
            prev_val = v

        if d_solid:
            svg.append(f'<path d="{" ".join(d_solid)}" fill="none" stroke="{scol}" stroke-width="2.2"/>')

    svg.append("</g>")

    # Tiny legend in bottom bar
    ly = height - 12.0
    svg.append(
        f'<text x="24" y="{_fmt(ly)}" font-size="11" fill="{palette["text_muted"]}">'
        f'{_esc(legend_txt)}'
        f'</text>'
    )
    svg.append("</svg>")
    return "\n".join(svg)


# ---------------------------------------------------------------------------
# Built-in Self-Test (3 Reference Circuits + XML & Bounding-Box Audit)
# ---------------------------------------------------------------------------

def _audit_svg_xml_and_coords(svg_str: str) -> dict[str, Any]:
    """Validate XML well-formedness, viewBox, and absence of NaN/Inf/None coordinates."""
    assert svg_str.lstrip().startswith("<svg"), "SVG must start with <svg"
    assert not re.search(r"(?<![A-Za-z])(NaN|nan|Infinity|-Infinity|inf|-inf)(?![A-Za-z])", svg_str), "Found NaN/Inf in SVG output!"
    assert not re.search(r"(?<![A-Za-z])None(?![A-Za-z])", svg_str), "Found None in SVG output!"
    root = ET.fromstring(svg_str)
    vb = root.attrib.get("viewBox", "")
    parts = [float(x) for x in vb.split()]
    assert len(parts) == 4 and parts[2] > 0 and parts[3] > 0, f"Invalid viewBox: {vb}"
    return {"tag": root.tag, "width": parts[2], "height": parts[3], "elements": sum(1 for _ in root.iter())}


def audit_svg_text_overlaps(svg_str: str) -> list[str]:
    """Audit rendered SVG XML for colliding <text> bounding boxes."""
    root = ET.fromstring(svg_str)
    boxes: list[tuple[str, float, float, float, float]] = []
    for el in root.iter():
        if not el.tag.endswith("text") or not el.text or not el.text.strip():
            continue
        txt = el.text.strip()
        x = float(el.attrib.get("x", 0.0))
        y = float(el.attrib.get("y", 0.0))
        fs = float(el.attrib.get("font-size", 12.0))
        anc = el.attrib.get("text-anchor", "start")
        w = _text_width_est(txt, fs) * 0.90
        if anc == "middle":
            x1, x2 = x - w / 2.0, x + w / 2.0
        elif anc == "end":
            x1, x2 = x - w, x
        else:
            x1, x2 = x, x + w
        y1, y2 = y - fs * 0.82, y + fs * 0.14
        boxes.append((txt, x1, y1, x2, y2))

    hits: list[str] = []
    for i in range(len(boxes)):
        t1, ax1, ay1, ax2, ay2 = boxes[i]
        for j in range(i + 1, len(boxes)):
            t2, bx1, by1, bx2, by2 = boxes[j]
            if ax1 < bx2 - 1.0 and ax2 > bx1 + 1.0 and ay1 < by2 - 1.0 and ay2 > by1 + 1.0:
                hits.append(f"TEXT OVERLAP: '{t1}' vs '{t2}' at ({ax1:.1f}, {ay1:.1f})")
    return hits


def _audit_layout_overlaps(netlist: dict[str, Any], check_text: bool = True) -> list[str]:
    """Verify ZERO body overlaps, wire-through-IC-body, different-net collinear overlaps, and text collisions."""
    nodes, signal_nets, power_pins, _bom = _build_scene(netlist)
    columns = _assign_columns_and_rows(nodes, signal_nets)
    segments, _junc, _lbls, _x1, _y1, _x2, _y2 = _route_schematic(
        columns, nodes, signal_nets, power_pins, _THEMES["light"]
    )
    issues: list[str] = []
    all_nodes = [n for col in columns for n in col]
    for i in range(len(all_nodes)):
        for j in range(i + 1, len(all_nodes)):
            a, b = all_nodes[i], all_nodes[j]
            if (a.body_x1 < b.body_x2 and a.body_x2 > b.body_x1 and
                a.body_y1 < b.body_y2 and a.body_y2 > b.body_y1):
                issues.append(f"BODY OVERLAP: {a.node_id} vs {b.node_id}")

    # Wire segment strictly passing inside any component body rectangle
    for s in segments:
        for n in all_nodes:
            if n.kind != "comp":
                continue
            eps = 1.5
            bx1, by1, bx2, by2 = n.body_x1 + eps, n.body_y1 + eps, n.body_x2 - eps, n.body_y2 - eps
            if s.is_horiz and by1 < s.y1 < by2:
                if s.x1 < bx2 and s.x2 > bx1:
                    issues.append(f"WIRE THROUGH BODY (H): net={s.net} y={s.y1:.1f} inside {n.node_id}")
            elif s.is_vert and bx1 < s.x1 < bx2:
                if s.y1 < by2 and s.y2 > by1:
                    issues.append(f"WIRE THROUGH BODY (V): net={s.net} x={s.x1:.1f} inside {n.node_id}")

    # Different-net collinear horizontal & vertical overlaps
    for i in range(len(segments)):
        a = segments[i]
        for j in range(i + 1, len(segments)):
            b = segments[j]
            if a.net == b.net:
                continue
            if a.is_horiz and b.is_horiz and abs(a.y1 - b.y1) < 1.5:
                ov = min(a.x2, b.x2) - max(a.x1, b.x1)
                if ov > 0.5:
                    issues.append(f"COLLINEAR OVERLAP (H): {a.net} vs {b.net} at y={a.y1:.1f} len={ov:.1f}px")
            elif a.is_vert and b.is_vert and abs(a.x1 - b.x1) < 1.5:
                ov = min(a.y2, b.y2) - max(a.y1, b.y1)
                if ov > 0.5:
                    issues.append(f"COLLINEAR OVERLAP (V): {a.net} vs {b.net} at x={a.x1:.1f} len={ov:.1f}px")

    if check_text:
        svg_str = render_schematic_svg(netlist, erc_result={"ok": True, "errors": [], "warnings": []}, theme="light")
        issues.extend(audit_svg_text_overlaps(svg_str))
    return issues


def _self_test() -> None:
    # 1. 3-bit Fibonacci LFSR (74HC74 x2 + 74HC86)
    lfsr = {
        "title": "3位 Fibonacci LFSR (74HC74 + 74HC86)",
        "description": "本原多项式 x^3 + x + 1，周期 7 (001->100->110->111->011->101->010)，U1A 用 PRE_N 置 1 防全零锁死",
        "components": [
            {"id": "U3A", "chip": "74HC86", "unit": "A", "label": "FB XOR"},
            {"id": "U1A", "chip": "74HC74", "unit": "A", "label": "FF2 (MSB)"},
            {"id": "U1B", "chip": "74HC74", "unit": "B", "label": "FF1"},
            {"id": "U2A", "chip": "74HC74", "unit": "A", "label": "FF0 (LSB)"},
            {"id": "R1", "chip": "RES", "unit": "A", "value": "330Ω"},
            {"id": "D1", "chip": "LED", "unit": "A", "label": "Q2", "value": "green"},
        ],
        "inputs": [
            {"name": "CLK", "kind": "clock", "default": 0},
            {"name": "RST_N", "kind": "reset_n", "default": 1},
        ],
        "outputs": [
            {"name": "Q2", "net": "Q2"},
            {"name": "Q1", "net": "Q1"},
            {"name": "Q0", "net": "Q0"},
        ],
        "nets": [
            {"name": "CLK", "nodes": ["CLK", "U1A.CLK", "U1B.CLK", "U2A.CLK"]},
            {"name": "RST_N", "nodes": ["RST_N", "U1A.PRE_N", "U1B.CLR_N", "U2A.CLR_N"]},
            {"name": "VCC", "nodes": ["VCC", "U1A.CLR_N", "U1B.PRE_N", "U2A.PRE_N"]},
            {"name": "FB", "nodes": ["U3A.Y", "U1A.D"]},
            {"name": "Q2", "nodes": ["U1A.Q", "U1B.D", "R1.P1", "Q2"]},
            {"name": "Q1", "nodes": ["U1B.Q", "U2A.D", "U3A.A", "Q1"]},
            {"name": "Q0", "nodes": ["U2A.Q", "U3A.B", "Q0"]},
            {"name": "LED_A", "nodes": ["R1.P2", "D1.A"]},
            {"name": "GND", "nodes": ["GND", "D1.K"]},
        ],
    }

    # 2. 1-bit Full Adder (74HC86 + 74HC00)
    adder = {
        "title": "1位全加器 (74HC86 + 74HC00)",
        "description": "S = A ⊕ B ⊕ Cin, Cout = (A·B) + (Cin·(A⊕B)) (全与非实现)",
        "components": [
            {"id": "U1A", "chip": "74HC86", "unit": "A"},
            {"id": "U1B", "chip": "74HC86", "unit": "B"},
            {"id": "U2A", "chip": "74HC00", "unit": "A"},
            {"id": "U2B", "chip": "74HC00", "unit": "B"},
            {"id": "U2C", "chip": "74HC00", "unit": "C"},
        ],
        "inputs": [
            {"name": "A", "kind": "signal", "default": 0},
            {"name": "B", "kind": "signal", "default": 0},
            {"name": "Cin", "kind": "signal", "default": 0},
        ],
        "outputs": [
            {"name": "S", "net": "SUM"},
            {"name": "Cout", "net": "COUT"},
        ],
        "nets": [
            {"name": "A", "nodes": ["A", "U1A.A", "U2A.A"]},
            {"name": "B", "nodes": ["B", "U1A.B", "U2A.B"]},
            {"name": "Cin", "nodes": ["Cin", "U1B.B", "U2B.B"]},
            {"name": "P", "nodes": ["U1A.Y", "U1B.A", "U2B.A"]},
            {"name": "N1", "nodes": ["U2A.Y", "U2C.A"]},
            {"name": "N2", "nodes": ["U2B.Y", "U2C.B"]},
            {"name": "SUM", "nodes": ["U1B.Y", "S"]},
            {"name": "COUT", "nodes": ["U2C.Y", "Cout"]},
        ],
    }

    # 3. 74HC161 + 74HC151 Sequence Generator (Lab 6)
    seqgen = {
        "title": "74HC161 + 74HC151 序列发生器 (实验6)",
        "description": "X=0 输出 01100011，X=1 输出 11001010；含 74HC01 开漏反相演示与 74HC48 七段显示",
        "components": [
            {"id": "U1", "chip": "74HC161", "unit": "A", "label": "模8计数器"},
            {"id": "U2", "chip": "74HC151", "unit": "A", "label": "8选1数据选择器"},
            {"id": "U3A", "chip": "74HC01", "unit": "A", "label": "OD反相"},
            {"id": "U4", "chip": "74HC48", "unit": "A", "label": "BCD译码"},
            {"id": "DISP", "chip": "SEG7_CC", "unit": "A", "label": "共阴数码管"},
        ],
        "inputs": [
            {"name": "CLK", "kind": "clock", "default": 0},
            {"name": "RST_N", "kind": "reset_n", "default": 1},
            {"name": "X", "kind": "signal", "default": 0},
        ],
        "outputs": [
            {"name": "Y", "net": "SEQ_Y"},
            {"name": "Y_N", "net": "SEQ_YN"},
        ],
        "nets": [
            {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
            {"name": "RST_N", "nodes": ["RST_N", "U1.CLR_N"]},
            {"name": "VCC", "nodes": ["VCC", "U1.LD_N", "U1.ENP", "U1.ENT", "U2.I1", "U2.I2", "U2.I6", "U2.I7", "U4.LT_N", "U4.BI_RBO_N", "U4.RBI_N"]},
            {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.E_N", "U2.I0", "U2.I3", "U2.I4", "U2.I5", "U4.D", "DISP.COM"]},
            {"name": "Q0", "nodes": ["U1.Q0", "U2.S0", "U4.A"]},
            {"name": "Q1", "nodes": ["U1.Q1", "U2.S1", "U4.B"]},
            {"name": "Q2", "nodes": ["U1.Q2", "U2.S2", "U4.C"]},
            {"name": "SEQ_Y", "nodes": ["U2.Y", "U3A.A", "U3A.B", "Y"]},
            {"name": "SEQ_YN", "nodes": ["U3A.Y", "Y_N"]},
            {"name": "SEG_A", "nodes": ["U4.a", "DISP.a"]},
            {"name": "SEG_B", "nodes": ["U4.b", "DISP.b"]},
            {"name": "SEG_C", "nodes": ["U4.c", "DISP.c"]},
            {"name": "SEG_D", "nodes": ["U4.d", "DISP.d"]},
            {"name": "SEG_E", "nodes": ["U4.e", "DISP.e"]},
            {"name": "SEG_F", "nodes": ["U4.f", "DISP.f"]},
            {"name": "SEG_G", "nodes": ["U4.g", "DISP.g"]},
        ],
    }

    for name, nl in [("LFSR", lfsr), ("FullAdder", adder), ("SeqGen161_151", seqgen)]:
        erc = {"ok": True, "errors": [], "warnings": []}
        svg_light = render_schematic_svg(nl, erc_result=erc, theme="light")
        svg_dark = render_schematic_svg(nl, erc_result=erc, theme="dark")
        info_l = _audit_svg_xml_and_coords(svg_light)
        info_d = _audit_svg_xml_and_coords(svg_dark)
        overlaps = _audit_layout_overlaps(nl)
        assert not overlaps, f"{name} layout issues: {overlaps}"
        print(f"[PASS] {name}: light {info_l['width']:.0f}x{info_l['height']:.0f} ({info_l['elements']} elems), dark {info_d['elements']} elems, 0 overlaps, 0 wire-through-body")

    # Waveform self-test (0, 1, Z, X)
    wf = {
        "CLK": [0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1],
        "RST_N": [0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
        "Q2": [1, 1, 1, 1, 0, 0, 1, 0, 1, 1, 1, 0],
        "Q1": [0, 0, 1, 1, 1, 0, 0, 1, 0, 1, 1, 0],
        "BUS_Z": [0, 1, "Z", "Z", 0, "X", 1, 1, "Z", 0, 1, 0],
    }
    wf_svg = render_waveform_svg(wf, title="3位 LFSR 仿真波形自检")
    wf_info = _audit_svg_xml_and_coords(wf_svg)
    print(f"[PASS] Waveform: {wf_info['width']:.0f}x{wf_info['height']:.0f} ({wf_info['elements']} elems)")


if __name__ == "__main__":
    _self_test()
