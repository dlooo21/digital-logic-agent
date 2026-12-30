# -*- coding: utf-8 -*-
"""Comprehensive QA test suite for digital-logic-agent.

Uses 100% Python 3.12 standard library (unittest).
Run with:
    python -m unittest discover -s tests -p "test_suite.py" -v
or directly:
    python tests/test_suite.py
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import shutil
import tempfile
from unittest.mock import patch

SOURCE_ROOT = Path(__file__).resolve().parent.parent
_sandbox = tempfile.TemporaryDirectory(prefix="dla-tests-")
PROJECT_ROOT = Path(_sandbox.name).resolve()
for source in SOURCE_ROOT.iterdir():
    if source.suffix in (".py", ".cmd", ".md", ".vbs"):
        shutil.copyfile(source, PROJECT_ROOT / source.name)
(PROJECT_ROOT / "web").mkdir()
shutil.copyfile(SOURCE_ROOT / "web/index.html", PROJECT_ROOT / "web/index.html")
(PROJECT_ROOT / "outputs").mkdir()
_lease = patch.dict(os.environ, DLA_STRATA_LEASE_FILE=str(PROJECT_ROOT / "outputs/test_lease.json"))
_lease.start()
unittest.addModuleCleanup(_sandbox.cleanup)
unittest.addModuleCleanup(_lease.stop)
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app  # noqa: E402
assert app.OUTPUTS_DIR.parent == PROJECT_ROOT
app._STRATA_URL = "http://127.0.0.1:0"
import chips  # noqa: E402
import prompts  # noqa: E402
import simulator  # noqa: E402
import svg_renderer  # noqa: E402

PYTHON_EXE = Path(sys.executable)
WEB_INDEX = PROJECT_ROOT / "web" / "index.html"
LAUNCHER_CMD = PROJECT_ROOT / "数电实验助手.cmd"
STRATA_URL = "http://127.0.0.1:8080"
NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------------------
# Reusable canonical netlist builders (course labs + extra kit chips)
# ---------------------------------------------------------------------------
def build_full_adder_netlist() -> dict[str, Any]:
    """Lab 3 Task 1: 1-bit Full Adder using 74HC86 (XOR) + 74HC00 (NAND)."""
    return {
        "title": "1位二进制全加器",
        "description": "示例三任务1：74HC86 + 74HC00 实现 S = A^B^Ci, Co = NAND(NAND(A,B), NAND(A^B,Ci))",
        "components": [
            {"id": "U1A", "chip": "74HC86", "unit": "A", "label": "XOR1"},
            {"id": "U1B", "chip": "74HC86", "unit": "B", "label": "XOR2"},
            {"id": "U2A", "chip": "74HC00", "unit": "A", "label": "NAND_AB"},
            {"id": "U2B", "chip": "74HC00", "unit": "B", "label": "NAND_PC"},
            {"id": "U2C", "chip": "74HC00", "unit": "C", "label": "NAND_CO"},
        ],
        "inputs": [
            {"name": "A", "kind": "signal", "default": 0},
            {"name": "B", "kind": "signal", "default": 0},
            {"name": "CI", "kind": "signal", "default": 0},
        ],
        "outputs": [
            {"name": "S", "net": "S"},
            {"name": "CO", "net": "CO"},
        ],
        "nets": [
            {"name": "A", "nodes": ["A", "U1A.A", "U2A.A"]},
            {"name": "B", "nodes": ["B", "U1A.B", "U2A.B"]},
            {"name": "CI", "nodes": ["CI", "U1B.B", "U2B.B"]},
            {"name": "P", "nodes": ["U1A.Y", "U1B.A", "U2B.A"]},
            {"name": "N_AB", "nodes": ["U2A.Y", "U2C.A"]},
            {"name": "N_PC", "nodes": ["U2B.Y", "U2C.B"]},
            {"name": "S", "nodes": ["U1B.Y"]},
            {"name": "CO", "nodes": ["U2C.Y"]},
        ],
    }


def build_lfsr3_netlist(all_zero_trap: bool = False) -> dict[str, Any]:
    """3-bit Fibonacci LFSR: Q2'=Q1^Q0, Q1'=Q2, Q0'=Q1.

    Proper reset sets Q2Q1Q0=001 -> 100 -> 110 -> 111 -> 011 -> 101 -> 010 -> 001.
    If all_zero_trap=True, all CLR_N are tied to RST_N (locks in 000!).
    """
    if all_zero_trap:
        ff0_pre = "VCC"
        ff0_clr = "RST_N"
    else:
        ff0_pre = "RST_N"
        ff0_clr = "VCC"
    return {
        "title": "3位Fibonacci LFSR" + ("(全0陷阱)" if all_zero_trap else ""),
        "description": "3×74HC74 + 74HC86，7态循环 001->100->110->111->011->101->010->001",
        "components": [
            {"id": "U1A", "chip": "74HC74", "unit": "A", "label": "FF2(MSB)"},
            {"id": "U1B", "chip": "74HC74", "unit": "B", "label": "FF1"},
            {"id": "U2A", "chip": "74HC74", "unit": "A", "label": "FF0(LSB)"},
            {"id": "U3A", "chip": "74HC86", "unit": "A", "label": "FB_XOR"},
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
            {"name": "RST_N", "nodes": ["RST_N", "U1A.CLR_N", "U1B.CLR_N", f"U2A.{'CLR_N' if all_zero_trap else 'PRE_N'}"]},
            {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N", "U1B.PRE_N", f"U2A.{'PRE_N' if all_zero_trap else 'CLR_N'}"]},
            {"name": "Q2", "nodes": ["U1A.Q", "U1B.D", "U3A.A"]},
            {"name": "Q1", "nodes": ["U1B.Q", "U2A.D"]},
            {"name": "Q0", "nodes": ["U2A.Q", "U3A.B"]},
            {"name": "FB", "nodes": ["U3A.Y", "U1A.D"]},
        ],
    }


def build_lab5_div4_netlist() -> dict[str, Any]:
    """Lab 5 Task 2: 74HC74 2-bit asynchronous binary up-counter (4-divider)."""
    return {
        "title": "74HC74两位异步加法计数器(4分频)",
        "description": "示例五任务2：1Q_N 接 1D 和 2CLK，实现 2 分频和 4 分频",
        "components": [
            {"id": "U1A", "chip": "74HC74", "unit": "A", "label": "FF0(LSB)"},
            {"id": "U1B", "chip": "74HC74", "unit": "B", "label": "FF1(MSB)"},
        ],
        "inputs": [
            {"name": "CLK", "kind": "clock", "default": 0},
            {"name": "RST_N", "kind": "reset_n", "default": 1},
        ],
        "outputs": [
            {"name": "Q1", "net": "Q1"},
            {"name": "Q0", "net": "Q0"},
        ],
        "nets": [
            {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
            {"name": "RST_N", "nodes": ["RST_N", "U1A.CLR_N", "U1B.CLR_N"]},
            {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N", "U1B.PRE_N"]},
            {"name": "Q0", "nodes": ["U1A.Q"]},
            {"name": "Q0_N", "nodes": ["U1A.Q_N", "U1A.D", "U1B.CLK"]},
            {"name": "Q1", "nodes": ["U1B.Q"]},
            {"name": "Q1_N", "nodes": ["U1B.Q_N", "U1B.D"]},
        ],
    }


def build_lab5_running_led_netlist() -> dict[str, Any]:
    """Lab 5 Task 3: Self-starting 3-on-1-off right-shift running LED.

    D1 = NAND(Q1, Q2, Q3), Q2=Q1, Q3=Q2, Q4=Q3 -> 0111->1011->1101->1110->0111.
    """
    return {
        "title": "74HC74 3亮1暗右移流水灯",
        "description": "示例五任务3：2×74HC74 + 74HC20 全自启动 0111->1011->1101->1110",
        "components": [
            {"id": "U1A", "chip": "74HC74", "unit": "A", "label": "FF1"},
            {"id": "U1B", "chip": "74HC74", "unit": "B", "label": "FF2"},
            {"id": "U2A", "chip": "74HC74", "unit": "A", "label": "FF3"},
            {"id": "U2B", "chip": "74HC74", "unit": "B", "label": "FF4"},
            {"id": "U3A", "chip": "74HC20", "unit": "A", "label": "NAND4_FB"},
        ],
        "inputs": [
            {"name": "CLK", "kind": "clock", "default": 0},
            {"name": "RST_N", "kind": "reset_n", "default": 1},
        ],
        "outputs": [
            {"name": "Q1", "net": "Q1"},
            {"name": "Q2", "net": "Q2"},
            {"name": "Q3", "net": "Q3"},
            {"name": "Q4", "net": "Q4"},
        ],
        "nets": [
            {"name": "CLK", "nodes": ["CLK", "U1A.CLK", "U1B.CLK", "U2A.CLK", "U2B.CLK"]},
            {"name": "RST_N", "nodes": ["RST_N", "U1A.CLR_N", "U1B.PRE_N", "U2A.PRE_N", "U2B.PRE_N"]},
            {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N", "U1B.CLR_N", "U2A.CLR_N", "U2B.CLR_N", "U3A.D"]},
            {"name": "Q1", "nodes": ["U1A.Q", "U1B.D", "U3A.A"]},
            {"name": "Q2", "nodes": ["U1B.Q", "U2A.D", "U3A.B"]},
            {"name": "Q3", "nodes": ["U2A.Q", "U2B.D", "U3A.C"]},
            {"name": "Q4", "nodes": ["U2B.Q"]},
            {"name": "D1", "nodes": ["U3A.Y", "U1A.D"]},
        ],
    }


def build_lab6_seqgen_netlist(x_default: int = 0) -> dict[str, Any]:
    """Lab 6: 74HC161 + 74HC151 + 74HC04 controllable sequence generator.

    x=0 -> 01100011, x=1 -> 11001010.
    """
    return {
        "title": "可控序列信号发生器(74HC161+74HC151)",
        "description": "示例六：x=0 输出 01100011，x=1 输出 11001010",
        "components": [
            {"id": "U1", "chip": "74HC161", "unit": "A", "label": "MOD8_CNT"},
            {"id": "U2", "chip": "74HC151", "unit": "A", "label": "MUX8"},
            {"id": "U3A", "chip": "74HC04", "unit": "A", "label": "INV_X"},
        ],
        "inputs": [
            {"name": "CLK", "kind": "clock", "default": 0},
            {"name": "RST_N", "kind": "reset_n", "default": 1},
            {"name": "X", "kind": "signal", "default": x_default},
        ],
        "outputs": [
            {"name": "QC", "net": "Q2"},
            {"name": "QB", "net": "Q1"},
            {"name": "QA", "net": "Q0"},
            {"name": "Y", "net": "Y"},
        ],
        "nets": [
            {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
            {"name": "RST_N", "nodes": ["RST_N", "U1.CLR_N"]},
            {"name": "VCC", "nodes": ["VCC", "U1.ENP", "U1.ENT", "U1.LD_N", "U2.I1", "U2.I6"]},
            {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.E_N", "U2.I3", "U2.I5"]},
            {"name": "X", "nodes": ["X", "U3A.A", "U2.I0", "U2.I4"]},
            {"name": "X_N", "nodes": ["U3A.Y", "U2.I2", "U2.I7"]},
            {"name": "Q0", "nodes": ["U1.Q0", "U2.S0"]},
            {"name": "Q1", "nodes": ["U1.Q1", "U2.S1"]},
            {"name": "Q2", "nodes": ["U1.Q2", "U2.S2"]},
            {"name": "Y", "nodes": ["U2.Y"]},
        ],
    }


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(url: str, method: str = "GET", payload: dict[str, Any] | None = None, timeout: float = 5.0) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            parsed = {"raw": body}
        return exc.code, parsed


def _strata_is_up() -> bool:
    try:
        status, data = _http_json(f"{STRATA_URL}/v1/models", timeout=2.0)
        return status == 200 and bool(data.get("data"))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 1. Rigorous Chip Pinout Cross-Audit
# ---------------------------------------------------------------------------
class TestChipPinoutCrossAudit(unittest.TestCase):
    EXPECTED_COUNT = 31

    def test_library_count_and_structural_integrity(self) -> None:
        all_chips = chips.list_chips()
        self.assertGreaterEqual(len(all_chips), 25)
        self.assertEqual(len(all_chips), self.EXPECTED_COUNT)
        for c in all_chips:
            with self.subTest(chip=c["name"]):
                used_pins: dict[int, str] = {}
                if c["vcc_pin"] is not None:
                    used_pins[c["vcc_pin"]] = "VCC"
                if c["gnd_pin"] is not None:
                    self.assertNotIn(c["gnd_pin"], used_pins, f"{c['name']} VCC/GND collide")
                    used_pins[c["gnd_pin"]] = "GND"
                pkg = c["package_pins"]
                shared_allowed = {
                    "74HC153": {"S0", "S1"},
                    "SEG7_CC": {"COM"},
                    "SEG7_CA": {"COM"},
                }.get(c["name"], set())
                for uid, pins in c["units"].items():
                    for pname, info in pins.items():
                        pnum = info["pin"]
                        self.assertGreaterEqual(pnum, 1)
                        self.assertLessEqual(pnum, pkg)
                        if pname in shared_allowed and pnum in used_pins:
                            continue
                        self.assertNotIn(
                            pnum,
                            used_pins,
                            f"{c['name']} duplicate physical pin {pnum}: {used_pins.get(pnum)} vs {uid}.{pname}",
                        )
                        used_pins[pnum] = f"{uid}.{pname}"

    def _assert_unit_pins(self, chip_name: str, expected: dict[str, dict[str, int]]) -> None:
        c = chips.get_chip(chip_name)
        self.assertIsNotNone(c, f"Missing chip {chip_name}")
        assert c is not None
        for uid, emap in expected.items():
            actual = {k: v["pin"] for k, v in c["units"][uid].items()}
            self.assertEqual(actual, emap, f"{chip_name} unit {uid} pinout mismatch")

    def test_74hc01_vs_74hc03_pin_swap(self) -> None:
        c01 = chips.get_chip("74HC01")
        c03 = chips.get_chip("74HC03")
        assert c01 is not None and c03 is not None
        self.assertEqual(c01["output_type"], "open_drain")
        self.assertEqual(c03["output_type"], "open_drain")
        self._assert_unit_pins("74HC01", {
            "A": {"A": 2, "B": 3, "Y": 1},
            "B": {"A": 5, "B": 6, "Y": 4},
            "C": {"A": 8, "B": 9, "Y": 10},
            "D": {"A": 11, "B": 12, "Y": 13},
        })
        self._assert_unit_pins("74HC03", {
            "A": {"A": 1, "B": 2, "Y": 3},
            "B": {"A": 4, "B": 5, "Y": 6},
            "C": {"A": 9, "B": 10, "Y": 8},
            "D": {"A": 12, "B": 13, "Y": 11},
        })

    def test_74hc12_triple_nand3_od(self) -> None:
        c12 = chips.get_chip("74HC12")
        assert c12 is not None
        self.assertEqual(c12["output_type"], "open_drain")
        self._assert_unit_pins("74HC12", {
            "A": {"A": 1, "B": 2, "C": 13, "Y": 12},
            "B": {"A": 3, "B": 4, "C": 5, "Y": 6},
            "C": {"A": 9, "B": 10, "C": 11, "Y": 8},
        })

    def test_74hc125_and_74hc126_datasheet_pinouts(self) -> None:
        """Per TI SN74HC125 and SN74HC126 datasheets, pin positions match identically."""
        self._assert_unit_pins("74HC125", {
            "A": {"OE_N": 1, "A": 2, "Y": 3},
            "B": {"OE_N": 4, "A": 5, "Y": 6},
            "C": {"OE_N": 10, "A": 9, "Y": 8},
            "D": {"OE_N": 13, "A": 12, "Y": 11},
        })
        self._assert_unit_pins("74HC126", {
            "A": {"OE": 1, "A": 2, "Y": 3},
            "B": {"OE": 4, "A": 5, "Y": 6},
            "C": {"OE": 10, "A": 9, "Y": 8},
            "D": {"OE": 13, "A": 12, "Y": 11},
        })

    def test_74hc48_pinout(self) -> None:
        c48 = chips.get_chip("74HC48")
        assert c48 is not None
        self.assertEqual((c48["package_pins"], c48["vcc_pin"], c48["gnd_pin"]), (16, 16, 8))
        self._assert_unit_pins("74HC48", {
            "A": {
                "A": 7, "B": 1, "C": 2, "D": 6,
                "LT_N": 3, "BI_RBO_N": 4, "RBI_N": 5,
                "a": 13, "b": 12, "c": 11, "d": 10, "e": 9, "f": 15, "g": 14,
            }
        })

    def test_74hc244_245_374_573_dip20_pinouts(self) -> None:
        for name in ("74HC244", "74HC245", "74HC374", "74HC573"):
            c = chips.get_chip(name)
            assert c is not None
            self.assertEqual((c["package_pins"], c["vcc_pin"], c["gnd_pin"]), (20, 20, 10))
            self.assertEqual(c["output_type"], "tristate")
        self._assert_unit_pins("74HC244", {
            "A": {"OE_N": 1, "A0": 2, "A1": 4, "A2": 6, "A3": 8, "Y0": 18, "Y1": 16, "Y2": 14, "Y3": 12},
            "B": {"OE_N": 19, "A0": 17, "A1": 15, "A2": 13, "A3": 11, "Y0": 3, "Y1": 5, "Y2": 7, "Y3": 9},
        })
        self._assert_unit_pins("74HC245", {
            "A": {
                "DIR": 1, "OE_N": 19,
                "A0": 2, "A1": 3, "A2": 4, "A3": 5, "A4": 6, "A5": 7, "A6": 8, "A7": 9,
                "B0": 18, "B1": 17, "B2": 16, "B3": 15, "B4": 14, "B5": 13, "B6": 12, "B7": 11,
            }
        })
        self._assert_unit_pins("74HC374", {
            "A": {
                "OE_N": 1, "CLK": 11,
                "D0": 3, "D1": 4, "D2": 7, "D3": 8, "D4": 13, "D5": 14, "D6": 17, "D7": 18,
                "Q0": 2, "Q1": 5, "Q2": 6, "Q3": 9, "Q4": 12, "Q5": 15, "Q6": 16, "Q7": 19,
            }
        })
        self._assert_unit_pins("74HC573", {
            "A": {
                "OE_N": 1, "LE": 11,
                "D0": 2, "D1": 3, "D2": 4, "D3": 5, "D4": 6, "D5": 7, "D6": 8, "D7": 9,
                "Q0": 19, "Q1": 18, "Q2": 17, "Q3": 16, "Q4": 15, "Q5": 14, "Q6": 13, "Q7": 12,
            }
        })

    def test_cd4007_and_74hc74_161_191_194_pinouts(self) -> None:
        self._assert_unit_pins("CD4007", {
            "A": {"1G": 6, "1DP": 13, "1DN": 8},
            "B": {"2G": 3, "2SP": 2, "2DP": 1, "2SN": 4, "2DN": 5},
            "C": {"3G": 10, "3SP": 11, "3SN": 9, "3Y": 12},
        })
        self._assert_unit_pins("74HC74", {
            "A": {"CLR_N": 1, "D": 2, "CLK": 3, "PRE_N": 4, "Q": 5, "Q_N": 6},
            "B": {"CLR_N": 13, "D": 12, "CLK": 11, "PRE_N": 10, "Q": 9, "Q_N": 8},
        })
        self._assert_unit_pins("74HC161", {
            "A": {
                "CLR_N": 1, "CLK": 2, "D0": 3, "D1": 4, "D2": 5, "D3": 6,
                "ENP": 7, "LD_N": 9, "ENT": 10,
                "Q0": 14, "Q1": 13, "Q2": 12, "Q3": 11, "RCO": 15,
            }
        })
        self._assert_unit_pins("74HC191", {
            "A": {
                "D0": 15, "D1": 1, "D2": 10, "D3": 9,
                "CTEN_N": 4, "D_U": 5, "LOAD_N": 11, "CLK": 14,
                "Q0": 3, "Q1": 2, "Q2": 6, "Q3": 7, "MAX_MIN": 12, "RCO_N": 13,
            }
        })
        self._assert_unit_pins("74HC194", {
            "A": {
                "CLR_N": 1, "DSR": 2, "D0": 3, "D1": 4, "D2": 5, "D3": 6, "DSL": 7,
                "S0": 9, "S1": 10, "CLK": 11,
                "Q0": 15, "Q1": 14, "Q2": 13, "Q3": 12,
            }
        })

    def test_aliases_and_lookup(self) -> None:
        self.assertEqual(chips.get_chip("01")["name"], "74HC01")
        self.assertEqual(chips.get_chip("573")["name"], "74HC573")
        self.assertEqual(chips.get_chip("4007")["name"], "CD4007")
        self.assertEqual(chips.get_chip("74LS48")["name"], "74HC48")
        od_hits = {c["name"] for c in chips.lookup_chip("开漏")}
        self.assertTrue({"74HC01", "74HC03", "74HC12"}.issubset(od_hits))


# ---------------------------------------------------------------------------
# 2. ERC Fault-Injection Tests
# ---------------------------------------------------------------------------
class TestERCFaultInjection(unittest.TestCase):
    def test_floating_cmos_input_caught(self) -> None:
        nl = {
            "title": "FloatingInput",
            "components": [{"id": "U1A", "chip": "74HC00", "unit": "A"}],
            "inputs": [{"name": "A", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                # U1A.B intentionally left floating!
                {"name": "Y", "nodes": ["U1A.Y"]},
            ],
        }
        erc = simulator.check_erc(nl)
        self.assertFalse(erc["ok"])
        self.assertTrue(any("悬空" in e for e in erc["errors"]), f"Expected floating error, got {erc}")

    def test_shorted_totem_pole_outputs_caught(self) -> None:
        nl = {
            "title": "TotemShort",
            "components": [
                {"id": "U1A", "chip": "74HC00", "unit": "A"},
                {"id": "U1B", "chip": "74HC00", "unit": "B"},
            ],
            "inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A", "U1B.A"]},
                {"name": "B", "nodes": ["B", "U1A.B", "U1B.B"]},
                {"name": "Y", "nodes": ["U1A.Y", "U1B.Y"]},
            ],
        }
        erc = simulator.check_erc(nl)
        self.assertFalse(erc["ok"])
        self.assertTrue(any("短接" in e or "短路" in e for e in erc["errors"]), f"Expected short error, got {erc}")

    def test_open_drain_without_pullup_warned(self) -> None:
        nl = {
            "title": "ODNoPullup",
            "components": [{"id": "U1A", "chip": "74HC01", "unit": "A"}],
            "inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                {"name": "B", "nodes": ["B", "U1A.B"]},
                {"name": "Y", "nodes": ["U1A.Y"]},
            ],
        }
        erc = simulator.check_erc(nl)
        self.assertTrue(erc["ok"])
        self.assertTrue(any("开漏" in w or "上拉" in w for w in erc["warnings"]), f"Expected OD warning, got {erc}")

    def test_lfsr_all_zero_clr_trap_caught(self) -> None:
        nl = build_lfsr3_netlist(all_zero_trap=True)
        erc = simulator.check_erc(nl)
        self.assertTrue(any("全0" in w or "锁死" in w for w in erc["warnings"]), f"Expected LFSR trap warning, got {erc}")

    def test_74hc74_illegal_pre_clr_both_low_caught(self) -> None:
        nl = {
            "title": "IllegalFF",
            "components": [{"id": "U1A", "chip": "74HC74", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock"}],
            "outputs": [{"name": "Q", "net": "Q"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
                {"name": "GND", "nodes": ["GND", "U1A.D", "U1A.PRE_N", "U1A.CLR_N"]},
                {"name": "Q", "nodes": ["U1A.Q"]},
            ],
        }
        erc = simulator.check_erc(nl)
        self.assertFalse(erc["ok"])

    def test_74hc48_with_seg7_ca_warned(self) -> None:
        nl = {
            "title": "BadSeg7",
            "components": [
                {"id": "U1", "chip": "74HC48", "unit": "A"},
                {"id": "DS1", "chip": "SEG7_CA", "unit": "A"},
            ],
            "inputs": [{"name": nm, "kind": "signal"} for nm in ("A", "B", "C", "D")],
            "outputs": [],
            "nets": [
                {"name": "A", "nodes": ["A", "U1.A"]},
                {"name": "B", "nodes": ["B", "U1.B"]},
                {"name": "C", "nodes": ["C", "U1.C"]},
                {"name": "D", "nodes": ["D", "U1.D"]},
                {"name": "VCC", "nodes": ["VCC", "U1.LT_N", "U1.BI_RBO_N", "U1.RBI_N", "DS1.COM"]},
                {"name": "SA", "nodes": ["U1.a", "DS1.a"]},
                {"name": "SB", "nodes": ["U1.b", "DS1.b"]},
                {"name": "SC", "nodes": ["U1.c", "DS1.c"]},
                {"name": "SD", "nodes": ["U1.d", "DS1.d"]},
                {"name": "SE", "nodes": ["U1.e", "DS1.e"]},
                {"name": "SF", "nodes": ["U1.f", "DS1.f"]},
                {"name": "SG", "nodes": ["U1.g", "DS1.g"]},
                {"name": "GND", "nodes": ["GND", "DS1.dp"]},
            ],
        }
        erc = simulator.check_erc(nl)
        self.assertTrue(any("共阳" in w or "SEG7_CA" in w for w in erc["warnings"]), f"Expected SEG7 mismatch warning, got {erc}")


# ---------------------------------------------------------------------------
# 3. Digital Simulation Tests (All Course Circuits + Extra Kit Chips)
# ---------------------------------------------------------------------------
class TestDigitalSimulation(unittest.TestCase):
    def test_full_adder_all_8_rows(self) -> None:
        res = simulator.simulate_netlist(build_full_adder_netlist(), mode="comb")
        self.assertTrue(res["ok"], res["erc"])
        self.assertEqual(len(res["truth_table"]), 8)
        for row in res["truth_table"]:
            a, b, ci = row["inputs"]["A"], row["inputs"]["B"], row["inputs"]["CI"]
            total = a + b + ci
            self.assertEqual(row["outputs"]["S"], total & 1, row)
            self.assertEqual(row["outputs"]["CO"], (total >> 1) & 1, row)

    def test_3bit_fibonacci_lfsr_exact_cycle(self) -> None:
        res = simulator.simulate_netlist(
            build_lfsr3_netlist(all_zero_trap=False),
            mode="seq",
            cycles=10,
            reset_cycles=1,
            check_self_start=True,
        )
        self.assertTrue(res["ok"], res["erc"])
        expected_cycle = ["001", "100", "110", "111", "011", "101", "010", "001"]
        seq = [
            f"{st['outputs']['Q2']}{st['outputs']['Q1']}{st['outputs']['Q0']}"
            for st in res["states"]
            if st["phase"] == "run"
        ]
        self.assertEqual(seq[:8], expected_cycle)
        self.assertEqual(res["cycle_info"]["period"], 7)
        self.assertIsNotNone(res["self_start"])
        self.assertFalse(res["self_start"]["is_self_starting"])
        self.assertTrue(any("000" in s for s in res["self_start"]["trapped_states"]))

    def test_lab5_74hc74_div4(self) -> None:
        res = simulator.simulate_netlist(build_lab5_div4_netlist(), mode="seq", cycles=8, reset_cycles=1)
        self.assertTrue(res["ok"], res["erc"])
        run_states = [f"{s['outputs']['Q1']}{s['outputs']['Q0']}" for s in res["states"] if s["phase"] == "run"]
        self.assertEqual(run_states[:8], ["00", "01", "10", "11", "00", "01", "10", "11"])

    def test_lab5_running_led_3on_1off_self_starting(self) -> None:
        res = simulator.simulate_netlist(
            build_lab5_running_led_netlist(),
            mode="seq",
            cycles=8,
            reset_cycles=1,
            check_self_start=True,
        )
        self.assertTrue(res["ok"], res["erc"])
        seq = [
            f"{s['outputs']['Q1']}{s['outputs']['Q2']}{s['outputs']['Q3']}{s['outputs']['Q4']}"
            for s in res["states"]
            if s["phase"] == "run"
        ]
        self.assertEqual(seq[:5], ["0111", "1011", "1101", "1110", "0111"])
        self.assertTrue(res["self_start"]["is_self_starting"])

    def test_lab6_sequence_generator_x0_and_x1(self) -> None:
        r0 = simulator.simulate_netlist(build_lab6_seqgen_netlist(x_default=0), mode="seq", cycles=10, reset_cycles=1)
        r1 = simulator.simulate_netlist(build_lab6_seqgen_netlist(x_default=1), mode="seq", cycles=10, reset_cycles=1)
        self.assertTrue(r0["ok"], r0["erc"])
        self.assertTrue(r1["ok"], r1["erc"])
        y0 = "".join(str(s["outputs"]["Y"]) for s in r0["states"] if s["phase"] == "run")
        y1 = "".join(str(s["outputs"]["Y"]) for s in r1["states"] if s["phase"] == "run")
        self.assertTrue(y0.startswith("01100011"), f"x=0 got {y0}")
        self.assertTrue(y1.startswith("11001010"), f"x=1 got {y1}")

    def test_extra_74hc01_03_open_drain_wired_and(self) -> None:
        nl = {
            "title": "WiredAND_OD",
            "components": [
                {"id": "U1A", "chip": "74HC01", "unit": "A"},
                {"id": "U2A", "chip": "74HC03", "unit": "A"},
                {"id": "R1", "chip": "PULLUP", "unit": "A", "value": "10k"},
            ],
            "inputs": [{"name": nm, "kind": "signal"} for nm in ("A", "B", "C", "D")],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                {"name": "B", "nodes": ["B", "U1A.B"]},
                {"name": "C", "nodes": ["C", "U2A.A"]},
                {"name": "D", "nodes": ["D", "U2A.B"]},
                {"name": "Y", "nodes": ["U1A.Y", "U2A.Y", "R1.OUT"]},
            ],
        }
        res = simulator.simulate_netlist(nl, mode="comb")
        self.assertTrue(res["ok"], res["erc"])
        self.assertEqual(len(res["truth_table"]), 16)
        for row in res["truth_table"]:
            inp = row["inputs"]
            expected = (0 if (inp["A"] & inp["B"]) else 1) & (0 if (inp["C"] & inp["D"]) else 1)
            self.assertEqual(row["outputs"]["Y"], expected, row)

    def test_extra_74hc573_transparent_latch(self) -> None:
        nl = {
            "title": "Latch573",
            "components": [{"id": "U1", "chip": "74HC573", "unit": "A"}],
            "inputs": [
                {"name": "LE", "kind": "signal"},
                {"name": "OE_N", "kind": "signal"},
                {"name": "D0", "kind": "signal"},
                {"name": "D1", "kind": "signal"},
            ],
            "outputs": [{"name": "Q0", "net": "Q0"}, {"name": "Q1", "net": "Q1"}],
            "nets": [
                {"name": "LE", "nodes": ["LE", "U1.LE"]},
                {"name": "OE_N", "nodes": ["OE_N", "U1.OE_N"]},
                {"name": "D0", "nodes": ["D0", "U1.D0"]},
                {"name": "D1", "nodes": ["D1", "U1.D1"]},
                {"name": "GND", "nodes": ["GND", "U1.D2", "U1.D3", "U1.D4", "U1.D5", "U1.D6", "U1.D7"]},
                {"name": "Q0", "nodes": ["U1.Q0"]},
                {"name": "Q1", "nodes": ["U1.Q1"]},
            ],
        }
        vectors = [
            {"LE": 1, "OE_N": 0, "D0": 1, "D1": 0},
            {"LE": 0, "OE_N": 0, "D0": 0, "D1": 1},  # latched! stays 1,0
            {"LE": 0, "OE_N": 1, "D0": 0, "D1": 1},  # tristate Z
            {"LE": 0, "OE_N": 0, "D0": 0, "D1": 1},  # still 1,0
        ]
        res = simulator.simulate_netlist(nl, mode="comb", vectors=vectors)
        self.assertTrue(res["ok"], res["erc"])
        outs = [(r["outputs"]["Q0"], r["outputs"]["Q1"]) for r in res["truth_table"]]
        self.assertEqual(outs, [(1, 0), (1, 0), ("Z", "Z"), (1, 0)])

    def test_extra_74hc374_edge_dff(self) -> None:
        nl = {
            "title": "Reg374",
            "components": [{"id": "U1", "chip": "74HC374", "unit": "A"}],
            "inputs": [
                {"name": "CLK", "kind": "clock"},
                {"name": "D0", "kind": "signal", "default": 1},
                {"name": "OE_N", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Q0", "net": "Q0"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "D0", "nodes": ["D0", "U1.D0"]},
                {"name": "OE_N", "nodes": ["OE_N", "U1.OE_N"]},
                {"name": "GND", "nodes": ["GND", "U1.D1", "U1.D2", "U1.D3", "U1.D4", "U1.D5", "U1.D6", "U1.D7"]},
                {"name": "Q0", "nodes": ["U1.Q0"]},
            ],
        }
        res = simulator.simulate_netlist(nl, mode="seq", cycles=4, reset_cycles=0)
        self.assertTrue(res["ok"], res["erc"])
        self.assertEqual(res["states"][1]["outputs"]["Q0"], 1)

    def test_extra_74hc244_and_245_tristate(self) -> None:
        nl244 = {
            "title": "Buf244",
            "components": [{"id": "U1", "chip": "74HC244", "unit": "A"}],
            "inputs": [{"name": "OE_N", "kind": "signal"}, {"name": "A0", "kind": "signal"}],
            "outputs": [{"name": "Y0", "net": "Y0"}],
            "nets": [
                {"name": "OE_N", "nodes": ["OE_N", "U1.OE_N"]},
                {"name": "A0", "nodes": ["A0", "U1.A0"]},
                {"name": "GND", "nodes": ["GND", "U1.A1", "U1.A2", "U1.A3"]},
                {"name": "Y0", "nodes": ["U1.Y0"]},
            ],
        }
        r244 = simulator.simulate_netlist(nl244, mode="comb")
        self.assertTrue(r244["ok"], r244["erc"])
        for row in r244["truth_table"]:
            exp = "Z" if row["inputs"]["OE_N"] == 1 else row["inputs"]["A0"]
            self.assertEqual(row["outputs"]["Y0"], exp, row)

        nl245 = {
            "title": "Xcvr245",
            "components": [{"id": "U1", "chip": "74HC245", "unit": "A"}],
            "inputs": [
                {"name": "DIR", "kind": "signal"},
                {"name": "OE_N", "kind": "signal"},
                {"name": "A0", "kind": "signal"},
            ],
            "outputs": [{"name": "B0", "net": "B0"}],
            "nets": [
                {"name": "DIR", "nodes": ["DIR", "U1.DIR"]},
                {"name": "OE_N", "nodes": ["OE_N", "U1.OE_N"]},
                {"name": "A0", "nodes": ["A0", "U1.A0"]},
                {"name": "GND", "nodes": ["GND", "U1.A1", "U1.A2", "U1.A3", "U1.A4", "U1.A5", "U1.A6", "U1.A7"]},
                {"name": "B0", "nodes": ["U1.B0"]},
            ],
        }
        r245 = simulator.simulate_netlist(
            nl245,
            mode="comb",
            vectors=[
                {"DIR": 1, "OE_N": 0, "A0": 1},
                {"DIR": 1, "OE_N": 0, "A0": 0},
                {"DIR": 1, "OE_N": 1, "A0": 1},
                {"DIR": 0, "OE_N": 0, "A0": 1},
            ],
        )
        self.assertTrue(r245["ok"], r245["erc"])
        self.assertEqual([r["outputs"]["B0"] for r in r245["truth_table"]], [1, 0, "Z", "Z"])

    def test_extra_74hc48_bcd_to_7seg(self) -> None:
        nl = {
            "title": "BCD7Seg",
            "components": [{"id": "U1", "chip": "74HC48", "unit": "A"}],
            "inputs": [{"name": nm, "kind": "signal"} for nm in ("D", "C", "B", "A")],
            "outputs": [{"name": s, "net": s} for s in ("a", "b", "c", "d", "e", "f", "g")],
            "nets": [
                {"name": "D", "nodes": ["D", "U1.D"]},
                {"name": "C", "nodes": ["C", "U1.C"]},
                {"name": "B", "nodes": ["B", "U1.B"]},
                {"name": "A", "nodes": ["A", "U1.A"]},
                {"name": "VCC", "nodes": ["VCC", "U1.LT_N", "U1.BI_RBO_N", "U1.RBI_N"]},
                *[{"name": s, "nodes": [f"U1.{s}"]} for s in ("a", "b", "c", "d", "e", "f", "g")],
            ],
        }
        res = simulator.simulate_netlist(nl, mode="comb")
        self.assertTrue(res["ok"], res["erc"])
        # Expected active-high (a,b,c,d,e,f,g) for digits 0..9
        expected = {
            0: (1, 1, 1, 1, 1, 1, 0),
            1: (0, 1, 1, 0, 0, 0, 0),
            2: (1, 1, 0, 1, 1, 0, 1),
            3: (1, 1, 1, 1, 0, 0, 1),
            4: (0, 1, 1, 0, 0, 1, 1),
            5: (1, 0, 1, 1, 0, 1, 1),
            6: (0, 0, 1, 1, 1, 1, 1),  # standard 7448/LS48 '6' omits segment 'a'
            7: (1, 1, 1, 0, 0, 0, 0),
            8: (1, 1, 1, 1, 1, 1, 1),
            9: (1, 1, 1, 0, 0, 1, 1),  # standard 7448/LS48 '9' omits segment 'd'
        }
        for row in res["truth_table"]:
            inp = row["inputs"]
            val = (inp["D"] << 3) | (inp["C"] << 2) | (inp["B"] << 1) | inp["A"]
            if val in expected:
                got = tuple(row["outputs"][s] for s in ("a", "b", "c", "d", "e", "f", "g"))
                if val in (6, 9):
                    # Accept either classic 74LS48 tail-less or modern tail-full 6/9
                    alt = (1, 0, 1, 1, 1, 1, 1) if val == 6 else (1, 1, 1, 1, 0, 1, 1)
                    self.assertIn(got, (expected[val], alt), f"Digit {val} got {got}")
                else:
                    self.assertEqual(got, expected[val], f"Digit {val} got {got}")

    def test_extra_cd4007_inverter(self) -> None:
        nl = {
            "title": "CD4007Inv",
            "components": [{"id": "U1C", "chip": "CD4007", "unit": "C"}],
            "inputs": [{"name": "IN", "kind": "signal"}],
            "outputs": [{"name": "OUT", "net": "OUT"}],
            "nets": [
                {"name": "IN", "nodes": ["IN", "U1C.3G"]},
                {"name": "VCC", "nodes": ["VCC", "U1C.3SP"]},
                {"name": "GND", "nodes": ["GND", "U1C.3SN"]},
                {"name": "OUT", "nodes": ["U1C.3Y"]},
            ],
        }
        res = simulator.simulate_netlist(nl, mode="comb")
        self.assertTrue(res["ok"], res["erc"])
        for row in res["truth_table"]:
            self.assertEqual(row["outputs"]["OUT"], 1 - row["inputs"]["IN"], row)

    def test_export_wiring_merges_u1_units(self) -> None:
        wiring = simulator.export_wiring(build_full_adder_netlist())
        desigs = {item["designator"]: item for item in wiring["bom"]}
        self.assertIn("U1", desigs)
        self.assertIn("U2", desigs)
        self.assertEqual(desigs["U1"]["chip"], "74HC86")
        self.assertEqual(set(desigs["U1"]["units_used"]), {"U1A", "U1B"})
        self.assertEqual(desigs["U2"]["chip"], "74HC00")
        self.assertEqual(set(desigs["U2"]["units_used"]), {"U2A", "U2B", "U2C"})


# ---------------------------------------------------------------------------
# 4. SVG Renderer Validation Tests
# ---------------------------------------------------------------------------
class TestSVGRenderer(unittest.TestCase):
    def _validate_svg(self, svg_text: str, label: str) -> ET.Element:
        self.assertIsInstance(svg_text, str)
        self.assertIn("<svg", svg_text)
        self.assertNotIn("NaN", svg_text, f"{label} contains NaN")
        self.assertNotIn("None", svg_text, f"{label} contains None")
        self.assertNotIn("inf", svg_text.lower().replace("info", ""), f"{label} may contain Inf")
        root = ET.fromstring(svg_text)
        vb = root.attrib.get("viewBox", "")
        parts = [float(x) for x in vb.replace(",", " ").split()]
        self.assertEqual(len(parts), 4, f"{label} bad viewBox: {vb}")
        self.assertGreater(parts[2], 100, f"{label} zero/tiny width")
        self.assertGreater(parts[3], 80, f"{label} zero/tiny height")
        for el in root.iter():
            for k, v in el.attrib.items():
                if k in ("x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "width", "height"):
                    if v.endswith("%"):
                        continue
                    val = float(re.sub(r"px$", "", v))
                    self.assertTrue(math.isfinite(val), f"{label} non-finite {k}={v}")
        return root

    def test_schematic_svgs_light_and_dark(self) -> None:
        cases = [
            ("FullAdder", build_full_adder_netlist()),
            ("LFSR", build_lfsr3_netlist()),
            ("SeqGen161_151", build_lab6_seqgen_netlist()),
            ("OpenDrain74HC01", {
                "title": "ODTest",
                "components": [
                    {"id": "U1A", "chip": "74HC01", "unit": "A"},
                    {"id": "R1", "chip": "PULLUP", "unit": "A", "value": "10k"},
                ],
                "inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
                "outputs": [{"name": "Y", "net": "Y"}],
                "nets": [
                    {"name": "A", "nodes": ["A", "U1A.A"]},
                    {"name": "B", "nodes": ["B", "U1A.B"]},
                    {"name": "Y", "nodes": ["U1A.Y", "R1.OUT"]},
                ],
            }),
        ]
        for name, nl in cases:
            erc = simulator.check_erc(nl)
            for theme in ("light", "dark"):
                with self.subTest(case=name, theme=theme):
                    svg = svg_renderer.render_schematic_svg(nl, erc_result=erc, theme=theme)
                    root = self._validate_svg(svg, f"{name}_{theme}")
                    paths = [el.attrib.get("d", "") for el in root.iter() if el.tag.endswith("path")]
                    self.assertGreaterEqual(len(paths), 2 if name == "OpenDrain74HC01" else 4)
                    if name == "FullAdder":
                        # IEEE XOR has curved Q/C segments; verify >=2 curved paths exist
                        curved = [d for d in paths if "Q" in d or "C" in d]
                        self.assertGreaterEqual(len(curved), 2, "Missing IEEE curved gate paths in FullAdder")
                    if name == "OpenDrain74HC01":
                        # Open-drain marker uses a diamond polygon
                        polys = list(root.iter("{http://www.w3.org/2000/svg}polygon"))
                        self.assertGreaterEqual(len(polys), 1, "Missing open-drain diamond marker")

    def test_waveform_svg_with_0_1_z_x(self) -> None:
        wf = {
            "CLK": [0, 1, 0, 1, 0, 1, 0, 1],
            "Q0": [0, 0, 1, 1, 0, 0, 1, 1],
            "BUS": [0, 1, "Z", "Z", "X", 1, 0, "Z"],
        }
        for theme in ("light", "dark"):
            svg = svg_renderer.render_waveform_svg(wf, title="测试波形", theme=theme)
            self._validate_svg(svg, f"waveform_{theme}")
            self.assertIn("BUS", svg)


# ---------------------------------------------------------------------------
# 5. Offline Hygiene & Windows Launcher Compliance
# ---------------------------------------------------------------------------
class TestOfflineAndLauncher(unittest.TestCase):
    def test_index_html_zero_external_urls(self) -> None:
        html = WEB_INDEX.read_text(encoding="utf-8")
        urls = re.findall(r"https?://[^\s\"'<>)]+", html, flags=re.IGNORECASE)
        allowed_prefixes = (
            "http://127.0.0.1",
            "https://127.0.0.1",
            "http://localhost",
            "https://localhost",
            "http://www.w3.org/2000/svg",
        )
        external = [u for u in urls if not any(u.lower().startswith(p) for p in allowed_prefixes)]
        self.assertEqual(external, [], f"External URLs found in web/index.html: {external}")

    def test_launcher_cmd_pure_ascii_and_crlf_only(self) -> None:
        if not LAUNCHER_CMD.is_file():
            self.skipTest("Optional legacy Windows .cmd launcher not present in clean desktop distribution")
        raw = LAUNCHER_CMD.read_bytes()
        non_ascii = [b for b in raw if b >= 128]
        self.assertEqual(non_ascii, [], "数电实验助手.cmd contains non-ASCII bytes!")
        # Remove all \r\n pairs; zero bare \n or bare \r should remain
        stripped = raw.replace(b"\r\n", b"")
        self.assertNotIn(b"\n", stripped, "数电实验助手.cmd contains bare LF!")
        self.assertNotIn(b"\r", stripped, "数电实验助手.cmd contains bare CR!")
        self.assertGreater(raw.count(b"\r\n"), 5)


# ---------------------------------------------------------------------------
# 6. HTTP Server Integration & Live Strata E2E Test
# ---------------------------------------------------------------------------
class TestHTTPServerIntegration(unittest.TestCase):
    proc: subprocess.Popen[bytes] | None = None
    port: int = 0
    base_url: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        cls.port = _find_free_port()
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.proc = subprocess.Popen(
            [str(PYTHON_EXE), str(PROJECT_ROOT / "app.py"), "--port", str(cls.port), "--strata-url", STRATA_URL if os.getenv("DLA_TEST_LIVE") == "1" else app._STRATA_URL],
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        deadline = time.time() + 15.0
        ready = False
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                err = cls.proc.stderr.read().decode("utf-8", errors="replace") if cls.proc.stderr else ""
                raise RuntimeError(f"app.py exited prematurely: {err}")
            try:
                status, _ = _http_json(f"{cls.base_url}/api/chips", timeout=1.5)
                if status == 200:
                    ready = True
                    break
            except Exception:
                time.sleep(0.15)
        if not ready:
            cls.tearDownClass()
            err = cls.proc.stderr.read().decode("utf-8", errors="replace") if (cls.proc and cls.proc.stderr) else ""
            raise RuntimeError(f"app.py failed to become ready on ephemeral port (stderr={err[:300]})")

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.proc is not None:
            cls.proc.terminate()
            try:
                cls.proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
                cls.proc.wait(timeout=2.0)

    def test_index_and_metadata_endpoints(self) -> None:
        with NO_PROXY_OPENER.open(f"{self.base_url}/", timeout=5.0) as resp:
            self.assertEqual(resp.status, 200)
            body = resp.read().decode("utf-8")
            self.assertIn("数电实验专精离线助手", body)

        st_h, health = _http_json(f"{self.base_url}/api/health")
        self.assertEqual(st_h, 200)
        self.assertEqual(health["chip_count"], 31)
        self.assertIn("strata_ready", health)

        st_c, chips_resp = _http_json(f"{self.base_url}/api/chips")
        self.assertEqual(st_c, 200)
        self.assertEqual(len(chips_resp["chips"]), 31)

        st_t, tpl_resp = _http_json(f"{self.base_url}/api/templates")
        self.assertEqual(st_t, 200)
        self.assertGreaterEqual(len(tpl_resp["templates"]), 9)

    def test_render_direct_full_adder_and_lfsr(self) -> None:
        st_fa, fa = _http_json(
            f"{self.base_url}/api/render_direct",
            method="POST",
            payload={"netlist": build_full_adder_netlist(), "mode": "comb"},
        )
        self.assertEqual(st_fa, 200, fa)
        self.assertTrue(fa["erc"]["ok"])
        self.assertEqual(len(fa["sim"]["truth_table"]), 8)
        ET.fromstring(fa["svg"])
        ET.fromstring(fa["svg_dark"])

        st_l, lfsr = _http_json(
            f"{self.base_url}/api/render_direct",
            method="POST",
            payload={"netlist": build_lfsr3_netlist(), "mode": "seq", "cycles": 10, "check_self_start": True},
        )
        self.assertEqual(st_l, 200, lfsr)
        self.assertTrue(lfsr["erc"]["ok"])
        self.assertEqual(lfsr["sim"]["cycle_info"]["period"], 7)
        ET.fromstring(lfsr["svg"])
        ET.fromstring(lfsr["waveform_svg"])

    @unittest.skipUnless(os.getenv("DLA_TEST_LIVE") == "1", "offline suite")
    def test_live_e2e_chat_with_strata(self) -> None:
        if not _strata_is_up():
            self.skipTest("Local Strata server on 127.0.0.1:8080 is not running")

        payload = {
            "session_id": "qa_e2e_test",
            "message": "请用1片74HC86(U1A)设计 Y = A XOR B，先调用 simulate_netlist 验证真值表，再调用 render_schematic 出图，最后简短说明。",
            "effort": "low",
        }
        req = urllib.request.Request(
            f"{self.base_url}/api/chat",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
            method="POST",
        )
        events: list[tuple[str, dict[str, Any]]] = []
        with NO_PROXY_OPENER.open(req, timeout=240.0) as resp:
            self.assertEqual(resp.status, 200)
            cur_event = ""
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if line.startswith("event:"):
                    cur_event = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    raw_data = line.split(":", 1)[1].strip()
                    try:
                        parsed = json.loads(raw_data)
                    except json.JSONDecodeError:
                        parsed = {"raw": raw_data}
                    events.append((cur_event, parsed))

        names = [e for e, _ in events]
        self.assertNotIn("error", names, f"SSE error event: {[d for e, d in events if e == 'error']}")
        self.assertIn("tool_start", names, f"Model did not call any tool! Events: {set(names)}")
        self.assertIn("tool_result", names)
        self.assertIn("done", names)
        called_tools = [d.get("name") for e, d in events if e == "tool_start"]
        self.assertIn("simulate_netlist", called_tools, f"Expected simulate_netlist, got {called_tools}")
        self.assertIn("render_schematic", called_tools, f"Expected render_schematic, got {called_tools}")
        artifacts = [d for e, d in events if e == "artifact"]
        self.assertTrue(any(a.get("svg") for a in artifacts), "Missing rendered SVG artifact in SSE stream")

        # Clean reset test session
        st_r, _ = _http_json(f"{self.base_url}/api/reset", method="POST", payload={"session_id": "qa_e2e_test"})
        self.assertEqual(st_r, 200)


# ---------------------------------------------------------------------------
# 7. Permanent Regression Tests for Independent Cross-Review (Astra #01-#31)
# ---------------------------------------------------------------------------
class TestAstraRegressions(unittest.TestCase):
    # --- chips.py (#01-#04, #22) ---
    def test_01_numeric_cross_unit_pin_rejected(self) -> None:
        comp = {"id": "U1A", "chip": "74HC00", "unit": "A"}
        self.assertIsNone(chips.resolve_pin(comp, "4"))
        self.assertIsNotNone(chips.resolve_pin(comp, "1"))
        self.assertEqual(chips.resolve_pin(comp, "3")["pin"], 3)
        # Ensure normalize_netlist never rewrites U1A.4 to pin 1
        nl = {
            "title": "CrossUnitNum",
            "components": [comp],
            "inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.4"]},
                {"name": "B", "nodes": ["B", "U1A.2"]},
                {"name": "Y", "nodes": ["U1A.3"]},
            ],
        }
        norm = chips.normalize_netlist(nl)
        self.assertIn("U1A.4", norm["nets"][0]["nodes"])
        erc = simulator.check_erc(nl)
        self.assertFalse(erc["ok"])

    def test_02_group_qualified_aliases_enforce_unit(self) -> None:
        self.assertIsNone(chips.resolve_pin({"id": "U1A", "chip": "74HC244", "unit": "A"}, "2OE_N"))
        self.assertEqual(chips.resolve_pin({"id": "U1B", "chip": "74HC244", "unit": "B"}, "2OE_N")["pin"], 19)
        self.assertIsNone(chips.resolve_pin({"id": "U1A", "chip": "74HC153", "unit": "A"}, "2I0"))
        self.assertIsNone(chips.resolve_pin({"id": "U1A", "chip": "74HC153", "unit": "A"}, "2E_N"))
        self.assertEqual(chips.resolve_pin({"id": "U1B", "chip": "74HC153", "unit": "B"}, "2E_N")["pin"], 15)

    def test_03_74hc126_rejects_oe_n_with_hint(self) -> None:
        comp = {"id": "U1A", "chip": "74HC126", "unit": "A"}
        self.assertIsNone(chips.resolve_pin(comp, "OE_N"))
        hint = chips.resolve_pin_error_hint(comp, "OE_N")
        self.assertIn("OE", hint)

    def test_04_numeric_power_pin_resolution(self) -> None:
        comp = {"id": "U1A", "chip": "74HC00", "unit": "A"}
        p14 = chips.resolve_pin(comp, "14")
        p7 = chips.resolve_pin(comp, "7")
        self.assertEqual((p14["pin_name"], p14["dir"]), ("VCC", "pwr"))
        self.assertEqual((p7["pin_name"], p7["dir"]), ("GND", "gnd"))

    def test_22_pullup_symbol_and_wiring_vcc(self) -> None:
        self.assertEqual(chips.get_chip("PULLUP")["symbol_type"], "pullup")
        nl = {
            "title": "OD_PU",
            "components": [
                {"id": "U1A", "chip": "74HC01", "unit": "A"},
                {"id": "R1", "chip": "PULLUP", "unit": "A", "value": "4.7k"},
            ],
            "inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                {"name": "B", "nodes": ["B", "U1A.B"]},
                {"name": "Y", "nodes": ["U1A.Y", "R1.OUT"]},
            ],
        }
        w = simulator.export_wiring(nl)
        self.assertTrue(w["ok"])
        vcc_nets = [pc for pc in w["pin_connections"] if pc["net"] == "VCC"]
        self.assertTrue(
            any(c["designator"] == "R1" and c["pin"] == 2 for pc in vcc_nets for c in pc["connections"]),
            f"Missing implicit R1 pin 2 -> VCC in {w['pin_connections']}",
        )
        self.assertEqual(svg_renderer._audit_layout_overlaps(nl), [])

    # --- simulator.py (#05-#20) ---
    def test_05_reversed_ic_power_pins_rejected(self) -> None:
        nl = {
            "title": "RevPower",
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "inputs": [{"name": "A", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                {"name": "Y", "nodes": ["U1A.Y"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.GND"]},
                {"name": "GND", "nodes": ["GND", "U1A.VCC"]},
            ],
        }
        erc = simulator.check_erc(nl)
        self.assertFalse(erc["ok"])

    def test_06_physical_package_conflicts_rejected(self) -> None:
        mixed = {
            "title": "MixedPkg",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "U1B", "chip": "74HC08", "unit": "B"},
            ],
            "inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A", "U1B.A"]},
                {"name": "B", "nodes": ["B", "U1B.B"]},
                {"name": "Y", "nodes": ["U1A.Y"]},
                {"name": "Y2", "nodes": ["U1B.Y"]},
            ],
        }
        self.assertFalse(simulator.check_erc(mixed)["ok"])
        w = simulator.export_wiring(mixed)
        self.assertFalse(w["ok"])
        self.assertEqual(w["bom"], [])

        dup_unit = {
            "title": "DupUnit",
            "components": [
                {"id": "U1", "chip": "74HC04", "unit": "A"},
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [{"name": "A", "kind": "signal"}],
            "outputs": [],
            "nets": [{"name": "A", "nodes": ["A", "U1.A", "U1A.A"]}],
        }
        self.assertFalse(simulator.check_erc(dup_unit)["ok"])

    def test_07_series_resistor_no_oscillation(self) -> None:
        nl = {
            "title": "SeriesRes",
            "components": [
                {"id": "R1", "chip": "RES", "unit": "A", "value": "1k"},
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [{"name": "A", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "R1.P1"]},
                {"name": "MID", "nodes": ["R1.P2", "U1A.A"]},
                {"name": "Y", "nodes": ["U1A.Y"]},
            ],
        }
        res = simulator.simulate_netlist(nl, mode="comb")
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["converged"])
        got = {r["inputs"]["A"]: r["outputs"]["Y"] for r in res["truth_table"]}
        self.assertEqual(got, {0: 1, 1: 0})

    def test_08_topological_41_inverters_and_ring_oscillator(self) -> None:
        # 41-stage inverter chain (acyclic) -> exact inversion in 1 topological pass
        n = 41
        comps = [{"id": f"U{i}", "chip": "74HC04", "unit": "A"} for i in range(1, n + 1)]
        nets = [{"name": "IN", "nodes": ["IN", "U1.A"]}]
        for i in range(1, n):
            nets.append({"name": f"N{i}", "nodes": [f"U{i}.Y", f"U{i+1}.A"]})
        nets.append({"name": "OUT", "nodes": [f"U{n}.Y"]})
        chain = {
            "title": "Inv41",
            "components": comps,
            "inputs": [{"name": "IN", "kind": "signal"}],
            "outputs": [{"name": "OUT", "net": "OUT"}],
            "nets": nets,
        }
        res = simulator.simulate_netlist(chain, mode="comb")
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["converged"])
        self.assertEqual({r["inputs"]["IN"]: r["outputs"]["OUT"] for r in res["truth_table"]}, {0: 1, 1: 0})

        # 3-inverter ring oscillator -> MUST report converged=False, ok=False
        ring = {
            "title": "RingOsc",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "U1B", "chip": "74HC04", "unit": "B"},
                {"id": "U1C", "chip": "74HC04", "unit": "C"},
            ],
            "inputs": [],
            "outputs": [{"name": "OUT", "net": "N3"}],
            "nets": [
                {"name": "N1", "nodes": ["U1A.Y", "U1B.A"]},
                {"name": "N2", "nodes": ["U1B.Y", "U1C.A"]},
                {"name": "N3", "nodes": ["U1C.Y", "U1A.A"]},
            ],
        }
        r_osc = simulator.simulate_netlist(ring, mode="comb")
        self.assertFalse(r_osc["ok"])
        self.assertFalse(r_osc["converged"])
        self.assertTrue(r_osc["unconverged_nets"])

    def test_09_74hc48_bi_rbo_n_leading_zero_blanking(self) -> None:
        nl = {
            "title": "HC48_RBI",
            "components": [{"id": "U1", "chip": "74HC48", "unit": "A"}],
            "inputs": [{"name": nm, "kind": "signal"} for nm in ("D", "C", "B", "A", "RBI_N")],
            "outputs": [
                {"name": "BI_RBO_N", "net": "BI_RBO_N"},
                {"name": "a", "net": "a"},
            ],
            "nets": [
                *[{"name": nm, "nodes": [nm, f"U1.{nm}"]} for nm in ("D", "C", "B", "A", "RBI_N")],
                {"name": "VCC", "nodes": ["VCC", "U1.LT_N"]},
                {"name": "BI_RBO_N", "nodes": ["U1.BI_RBO_N"]},
                {"name": "a", "nodes": ["U1.a"]},
            ],
        }
        res = simulator.simulate_netlist(
            nl,
            mode="comb",
            vectors=[
                {"D": 0, "C": 0, "B": 0, "A": 0, "RBI_N": 0},  # blanked: BI_RBO_N=0, a=0
                {"D": 0, "C": 0, "B": 0, "A": 0, "RBI_N": 1},  # digit 0: a=1
            ],
        )
        self.assertTrue(res["ok"], res)
        rows = res["truth_table"]
        self.assertEqual((rows[0]["outputs"]["BI_RBO_N"], rows[0]["outputs"]["a"]), (0, 0))
        self.assertEqual(rows[1]["outputs"]["a"], 1)

    def test_10_74hc245_direction_aware_erc_and_reverse_sim(self) -> None:
        undriven_b = {
            "title": "HC245_UndrivenB",
            "components": [{"id": "U1", "chip": "74HC245", "unit": "A"}],
            "inputs": [{"name": "A0", "kind": "signal"}],
            "outputs": [{"name": "A0_OUT", "net": "A0"}],
            "nets": [
                {"name": "GND", "nodes": ["GND", "U1.OE_N", "U1.DIR", "U1.B1", "U1.B2", "U1.B3", "U1.B4", "U1.B5", "U1.B6", "U1.B7"]},
                {"name": "A0", "nodes": ["A0", "U1.A0"]},
                # U1.B0 intentionally undriven while DIR=0 (B->A)!
            ],
        }
        erc = simulator.check_erc(undriven_b)
        self.assertFalse(erc["ok"], f"Expected undriven B0 error, got {erc}")

        rev_ok = {
            "title": "HC245_Rev",
            "components": [{"id": "U1", "chip": "74HC245", "unit": "A"}],
            "inputs": [{"name": "B0", "kind": "signal"}],
            "outputs": [{"name": "A0", "net": "A0"}],
            "nets": [
                {"name": "GND", "nodes": ["GND", "U1.OE_N", "U1.DIR", "U1.B1", "U1.B2", "U1.B3", "U1.B4", "U1.B5", "U1.B6", "U1.B7"]},
                {"name": "B0", "nodes": ["B0", "U1.B0"]},
                {"name": "A0", "nodes": ["U1.A0"]},
            ],
        }
        res = simulator.simulate_netlist(rev_ok, mode="comb")
        self.assertTrue(res["ok"], res)
        self.assertEqual({r["inputs"]["B0"]: r["outputs"]["A0"] for r in res["truth_table"]}, {0: 0, 1: 1})

    def test_11_9stage_74hc74_ripple_single_half_cycle(self) -> None:
        n = 9
        comps = [
            {"id": f"U{(i // 2) + 1}{'A' if i % 2 == 0 else 'B'}", "chip": "74HC74", "unit": "A" if i % 2 == 0 else "B"}
            for i in range(n)
        ]
        cids = [c["id"] for c in comps]
        nets = [
            {"name": "CLK", "nodes": ["CLK", f"{cids[0]}.CLK"]},
            {"name": "RST_N", "nodes": ["RST_N", *[f"{c}.PRE_N" for c in cids]]},
            {"name": "VCC", "nodes": ["VCC", *[f"{c}.CLR_N" for c in cids]]},
        ]
        for i in range(n):
            nets.append({"name": f"Q{i}", "nodes": [f"{cids[i]}.Q"]})
            qn_nodes = [f"{cids[i]}.Q_N", f"{cids[i]}.D"]
            if i + 1 < n:
                qn_nodes.append(f"{cids[i + 1]}.CLK")
            nets.append({"name": f"Q{i}_N", "nodes": qn_nodes})
        nl = {
            "title": "Ripple9",
            "components": comps,
            "inputs": [{"name": "CLK", "kind": "clock"}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": [{"name": f"Q{i}", "net": f"Q{i}"} for i in range(n)],
            "nets": nets,
        }
        res = simulator.simulate_netlist(nl, mode="seq", cycles=2, reset_cycles=1)
        self.assertTrue(res["ok"], res)
        run = [s for s in res["states"] if s["phase"] == "run"]
        # After reset all PRE_N=0 -> 111111111; first clock flips ALL 9 stages to 000000000!
        s0 = "".join(str(run[0]["outputs"][f"Q{i}"]) for i in range(n))
        s1 = "".join(str(run[1]["outputs"][f"Q{i}"]) for i in range(n))
        self.assertEqual(s0, "1" * n)
        self.assertEqual(s1, "0" * n)

    def test_12_cd4007_bidirectional_pin12_to_pin11(self) -> None:
        nl = {
            "title": "CD4007_Bidir",
            "components": [{"id": "U1C", "chip": "CD4007", "unit": "C"}],
            "inputs": [
                {"name": "G3", "kind": "signal"},
                {"name": "DRV12", "kind": "signal"},
            ],
            "outputs": [{"name": "P11", "net": "P11"}],
            "nets": [
                {"name": "G3", "nodes": ["G3", "U1C.3G"]},
                {"name": "DRV12", "nodes": ["DRV12", "U1C.3Y"]},
                {"name": "P11", "nodes": ["U1C.3SP"]},
                {"name": "GND", "nodes": ["GND", "U1C.3SN"]},
            ],
        }
        res = simulator.simulate_netlist(
            nl,
            mode="comb",
            vectors=[
                {"G3": 0, "DRV12": 1},  # PMOS3 ON -> 12->11 conducts 1
                {"G3": 0, "DRV12": 0},  # PMOS3 ON -> 12->11 conducts 0
                {"G3": 1, "DRV12": 1},  # PMOS3 OFF -> pin 11 Z
            ],
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual([r["outputs"]["P11"] for r in res["truth_table"]], [1, 0, "Z"])

    def test_13_14_74hc161_load_priority_unknown_data(self) -> None:
        nl = {
            "title": "HC161_LD",
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock"}],
            "outputs": [{"name": "Q0", "net": "Q0"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.ENP", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.LD_N", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "UNK", "nodes": ["U2A.Y", "U1.D0"]},
                {"name": "GND2", "nodes": ["U2A.A", "U2A.Y"]},  # forces unknown X on D0
                {"name": "Q0", "nodes": ["U1.Q0"]},
            ],
        }
        res = simulator.simulate_netlist(nl, mode="seq", cycles=2, reset_cycles=0)
        # Even if ERC fails due to contention, verify direct priority via clean netlist below:
        nl_clean = {
            "title": "HC161_LD_Clean",
            "components": [{"id": "U1", "chip": "74HC161", "unit": "A"}],
            "inputs": [
                {"name": "CLK", "kind": "clock"},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
            ],
            "outputs": [{"name": "Q0", "net": "Q0"}, {"name": "Q1", "net": "Q1"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1.ENP", "U1.ENT", "U1.D1"]},
                {"name": "GND", "nodes": ["GND", "U1.LD_N", "U1.D0", "U1.D2", "U1.D3"]},
                {"name": "Q0", "nodes": ["U1.Q0"]},
                {"name": "Q1", "nodes": ["U1.Q1"]},
            ],
        }
        r2 = simulator.simulate_netlist(nl_clean, mode="seq", cycles=3, reset_cycles=1)
        self.assertTrue(r2["ok"], r2)
        run = [s for s in r2["states"] if s["phase"] == "run"]
        # LD_N=0 loads D=0010 on every clock -> stays (Q1=1, Q0=0)
        self.assertEqual((run[1]["outputs"]["Q1"], run[1]["outputs"]["Q0"]), (1, 0))
        self.assertEqual((run[2]["outputs"]["Q1"], run[2]["outputs"]["Q0"]), (1, 0))
        self.assertFalse(res["ok"])

    def test_15_16_od_led_still_warns_and_sw_binding(self) -> None:
        od_led = {
            "title": "OD_LED",
            "components": [
                {"id": "U1A", "chip": "74HC03", "unit": "A"},
                {"id": "D1", "chip": "LED", "unit": "A"},
            ],
            "inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                {"name": "B", "nodes": ["B", "U1A.B"]},
                {"name": "Y", "nodes": ["U1A.Y", "D1.A"]},
                {"name": "GND", "nodes": ["GND", "D1.K"]},
            ],
        }
        erc = simulator.check_erc(od_led)
        self.assertTrue(any("上拉" in w or "开漏" in w for w in erc["warnings"]), f"LED must not suppress OD pull-up warning: {erc}")

        sw_unbound = {
            "title": "SW_Unbound",
            "components": [{"id": "SW1", "chip": "SW", "unit": "A"}, {"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "inputs": [],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [{"name": "N1", "nodes": ["SW1.OUT", "U1A.A"]}, {"name": "Y", "nodes": ["U1A.Y"]}],
        }
        erc_sw = simulator.check_erc(sw_unbound)
        self.assertTrue(erc_sw["errors"] or erc_sw["warnings"], f"Unbound SW should warn/error: {erc_sw}")

    def test_17_20_clockless_573_and_lab6_cycle16_and_191_194_12(self) -> None:
        # 74HC573 transparent latch -> zero missing-clock warning
        latch = {
            "title": "Latch573_NoClkWarn",
            "components": [{"id": "U1", "chip": "74HC573", "unit": "A"}],
            "inputs": [{"name": "LE", "kind": "signal"}, {"name": "D0", "kind": "signal"}],
            "outputs": [{"name": "Q0", "net": "Q0"}],
            "nets": [
                {"name": "LE", "nodes": ["LE", "U1.LE"]},
                {"name": "D0", "nodes": ["D0", "U1.D0"]},
                {"name": "GND", "nodes": ["GND", "U1.OE_N", "U1.D1", "U1.D2", "U1.D3", "U1.D4", "U1.D5", "U1.D6", "U1.D7"]},
                {"name": "Q0", "nodes": ["U1.Q0"]},
            ],
        }
        erc = simulator.check_erc(latch)
        self.assertTrue(erc["ok"], erc)
        self.assertFalse(any("时钟" in w for w in erc["warnings"]), f"Unexpected clock warning on 74HC573: {erc}")

        # Lab 6 cycles=16 detects 16-state full counter cycle & reports exhaustive self-start fields
        r16 = simulator.simulate_netlist(build_lab6_seqgen_netlist(0), mode="seq", cycles=16, reset_cycles=1, check_self_start=True)
        self.assertTrue(r16["ok"], r16)
        self.assertEqual(r16["cycle_info"]["period"], 16)
        ss = r16["self_start"]
        self.assertIn("exhaustive", ss)
        self.assertIn("states_checked", ss)
        self.assertIn("inconclusive_states", ss)
        self.assertTrue(ss["exhaustive"])
        self.assertTrue(ss["is_self_starting"])

        # 74HC12 open-drain NAND3 + PULLUP
        nl12 = {
            "title": "HC12_OD",
            "components": [
                {"id": "U1A", "chip": "74HC12", "unit": "A"},
                {"id": "R1", "chip": "PULLUP", "unit": "A"},
            ],
            "inputs": [{"name": nm, "kind": "signal"} for nm in ("A", "B", "C")],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                *[{"name": nm, "nodes": [nm, f"U1A.{nm}"]} for nm in ("A", "B", "C")],
                {"name": "Y", "nodes": ["U1A.Y", "R1.OUT"]},
            ],
        }
        r12 = simulator.simulate_netlist(nl12, mode="comb")
        self.assertTrue(r12["ok"], r12)
        for row in r12["truth_table"]:
            inp = row["inputs"]
            self.assertEqual(row["outputs"]["Y"], 0 if (inp["A"] & inp["B"] & inp["C"]) else 1)

        # 74HC191 down-count from 1 -> 0 -> 15 + RCO_N
        nl191 = {
            "title": "HC191_Down",
            "components": [{"id": "U1", "chip": "74HC191", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock"}, {"name": "LOAD_N", "kind": "reset_n", "default": 1}],
            "outputs": [
                *[{"name": f"Q{i}", "net": f"Q{i}"} for i in range(4)],
                {"name": "MAX_MIN", "net": "MAX_MIN"},
            ],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "LOAD_N", "nodes": ["LOAD_N", "U1.LOAD_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1.D_U", "U1.D0"]},
                {"name": "GND", "nodes": ["GND", "U1.CTEN_N", "U1.D1", "U1.D2", "U1.D3"]},
                *[{"name": f"Q{i}", "nodes": [f"U1.Q{i}"]} for i in range(4)],
                {"name": "MAX_MIN", "nodes": ["U1.MAX_MIN"]},
            ],
        }
        r191 = simulator.simulate_netlist(nl191, mode="seq", cycles=4, reset_cycles=1)
        self.assertTrue(r191["ok"], r191)
        vals = [
            (s["outputs"]["Q3"] << 3) | (s["outputs"]["Q2"] << 2) | (s["outputs"]["Q1"] << 1) | s["outputs"]["Q0"]
            for s in r191["states"] if s["phase"] == "run"
        ]
        self.assertEqual(vals[:3], [1, 0, 15])

        # 74HC194 shift-right (S1=0, S0=1, DSR=1)
        nl194 = {
            "title": "HC194_SR",
            "components": [{"id": "U1", "chip": "74HC194", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock"}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": [{"name": f"Q{i}", "net": f"Q{i}"} for i in range(4)],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1.S0", "U1.DSR"]},
                {"name": "GND", "nodes": ["GND", "U1.S1", "U1.DSL", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                *[{"name": f"Q{i}", "nodes": [f"U1.Q{i}"]} for i in range(4)],
            ],
        }
        r194 = simulator.simulate_netlist(nl194, mode="seq", cycles=5, reset_cycles=1)
        self.assertTrue(r194["ok"], r194)
        seq194 = [
            "".join(str(s["outputs"][f"Q{i}"]) for i in range(4))
            for s in r194["states"] if s["phase"] == "run"
        ]
        self.assertEqual(seq194[:5], ["0000", "1000", "1100", "1110", "1111"])

    # --- svg_renderer.py (#21, #23-#25) ---
    def test_21_23_24_25_svg_collinear_and_waveform_and_single_source(self) -> None:
        self.assertEqual(svg_renderer._audit_layout_overlaps(build_lab6_seqgen_netlist(0)), [])
        self.assertFalse(hasattr(svg_renderer, "_FALLBACK_DB"))
        wf1 = svg_renderer.render_waveform_svg({"CLK": [0]}, title="单样本短标题测试", theme="light", meta={"cycles": 1, "reset_cycles": 0})
        ET.fromstring(wf1)
        self.assertIn("采样点", wf1)
        self.assertNotIn("共 1 个周期", wf1)

    # --- app.py / prompts.py / .cmd (#26-#31) ---
    def test_26_31_backend_rev_health_sse_save_and_templates_and_cmd(self) -> None:
        import http.server
        import app as app_mod

        # Template pin lint: every U1A.PIN / U1B.PIN mentioned in LAB_TEMPLATES must resolve cleanly
        self.assertEqual(chips.resolve_pin({"id": "U1A", "chip": "74HC153", "unit": "A"}, "I0")["pin"], 6)
        self.assertEqual(chips.resolve_pin({"id": "U1B", "chip": "74HC153", "unit": "B"}, "E_N")["pin"], 15)
        for tpl in prompts.LAB_TEMPLATES:
            txt = f"{tpl['summary']} {tpl['convention']}"
            self.assertNotIn("1D0", txt, f"Stale 1D0 in {tpl['id']}")
            self.assertNotIn("2G_N", txt, f"Stale 2G_N in {tpl['id']}")

        # Malformed fallback tool args rejected (no silent {})
        calls, _ = prompts.parse_fallback_tool_calls('<tool_call>{"name":"lookup_chip","arguments":"bad"}</tool_call>')
        self.assertTrue(calls and calls[0].get("arg_error"))

        # netlist_rev invalidation & cached sim preservation
        sess = {"id": "rev_t", "messages": [], "artifacts": {}, "last_sim": None, "lock": threading.Lock()}
        fa = build_full_adder_netlist()
        _, art1, _ = app_mod._execute_tool("simulate_netlist", {"netlist": fa, "mode": "comb"}, sess)
        rev1 = art1["netlist_rev"]
        sess["last_sim"]["_sentinel"] = "keep_me"
        _, art2, _ = app_mod._execute_tool("render_schematic", {"netlist": fa}, sess)
        self.assertEqual(art2["netlist_rev"], rev1)
        self.assertEqual(art2["sim"].get("_sentinel"), "keep_me")
        self.assertTrue(art2.get("svg"))
        # Different failing netlist bumps rev & clears stale svg/wiring
        bad_nl = {"title": "BadB", "components": [{"id": "U1A", "chip": "74HC00", "unit": "A"}], "inputs": [], "outputs": [], "nets": []}
        _, art3, _ = app_mod._execute_tool("simulate_netlist", {"netlist": bad_nl, "mode": "comb"}, sess)
        self.assertGreater(art3["netlist_rev"], rev1)
        self.assertFalse(art3.get("svg"))
        self.assertIsNone(art3.get("wiring"))

        # Mock Strata server: empty models + SSE error + premature EOF
        mode_holder = {"mode": "empty"}

        class MockHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"data":[]}')

            def do_POST(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if mode_holder["mode"] == "error":
                    self.wfile.write(b'data: {"error":{"message":"upstream boom"}}\n\n')
                elif mode_holder["mode"] == "eof":
                    self.wfile.write(b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')
                self.wfile.flush()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        orig_url = app_mod._STRATA_URL
        try:
            app_mod._STRATA_URL = f"http://127.0.0.1:{srv.server_port}"
            h = app_mod._check_strata_health(force=True)
            self.assertFalse(h["strata_ready"])
            self.assertEqual(h["strata_status"], "empty_models")
            mode_holder["mode"] = "error"
            with self.assertRaises(app_mod.StrataStreamError):
                app_mod._stream_strata_completion([{"role": "user", "content": "hi"}], "low", lambda *a: None)
            mode_holder["mode"] = "eof"
            with self.assertRaises(app_mod.StrataStreamError):
                app_mod._stream_strata_completion([{"role": "user", "content": "hi"}], "low", lambda *a: None)
        finally:
            app_mod._STRATA_URL = orig_url
            srv.shutdown()
            srv.server_close()

        # Rapid back-to-back /api/save creates distinct dirs (cleaned after check)
        import shutil
        saved_dirs = []
        try:
            for _ in range(3):
                p = Path(app_mod._save_session_outputs(sess))
                saved_dirs.append(p)
            self.assertEqual(len({str(p) for p in saved_dirs}), 3)
        finally:
            for p in saved_dirs:
                shutil.rmtree(p, ignore_errors=True)

        # Launcher rejects unknown args & parses --ui-only --port in any order (Windows legacy .cmd only)
        if os.name == "nt" and LAUNCHER_CMD.is_file():
            cmd_res = subprocess.run(
                ["cmd.exe", "/c", str(LAUNCHER_CMD), "--ui-only", "--port", "8091", "--bogus"],
                capture_output=True,
                timeout=10,
            )
            self.assertNotEqual(cmd_res.returncode, 0)

    # --- README.md example JSON ERC check ---
    def test_readme_example_netlist_passes_erc(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        m = re.search(r"```json\s*(\{.*?\})\s*```", readme, flags=re.DOTALL)
        self.assertIsNotNone(m, "No JSON block found in README.md")
        nl = json.loads(m.group(1))
        erc = simulator.check_erc(nl)
        self.assertTrue(erc["ok"], f"README example Netlist failed ERC: {erc}")


# ---------------------------------------------------------------------------
# 8. Permanent Regression Tests for Round-2 Astra Re-Review (P0-01..P2-01)
# ---------------------------------------------------------------------------
class TestAstraRound2Regressions(unittest.TestCase):
    def test_p0_01_reversed_power_blocks_export_wiring(self) -> None:
        nl = {
            "title": "RevPowerWiring",
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "inputs": [{"name": "A", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                {"name": "Y", "nodes": ["U1A.Y"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.GND"]},
                {"name": "GND", "nodes": ["GND", "U1A.VCC"]},
            ],
        }
        self.assertFalse(simulator.check_erc(nl)["ok"])
        w = simulator.export_wiring(nl)
        self.assertFalse(w["ok"])
        self.assertEqual(w["bom"], [])
        self.assertEqual(w["pin_connections"], [])
        import app as app_mod
        md = app_mod._wiring_to_markdown(w, "RevPowerWiring")
        self.assertIn("已拦截", md)
        self.assertNotIn("## 物料清单", md)

    def test_p0_02_high_phase_gated_oscillation_sticky(self) -> None:
        nl = {
            "title": "GatedOsc",
            "components": [
                {"id": "U1A", "chip": "74HC74", "unit": "A"},
                {"id": "U2A", "chip": "74HC00", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock"}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": [{"name": "Q", "net": "Q"}, {"name": "F", "net": "F"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK", "U2A.A"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1A.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N"]},
                {"name": "F", "nodes": ["U2A.Y", "U2A.B", "U1A.D"]},
                {"name": "Q", "nodes": ["U1A.Q"]},
            ],
        }
        res = simulator.simulate_netlist(nl, mode="seq", cycles=3, reset_cycles=1)
        self.assertFalse(res["converged"])
        self.assertFalse(res["ok"])
        self.assertIn("F", res["unconverged_nets"])

    def _build_inv_ring(self, stages: int, with_res: bool = False) -> dict[str, Any]:
        comps = [{"id": f"U{i}", "chip": "74HC04", "unit": "A"} for i in range(1, stages + 1)]
        nets: list[dict[str, Any]] = []
        if with_res:
            comps.append({"id": "R1", "chip": "RES", "unit": "A", "value": "1k"})
            for i in range(1, stages):
                nets.append({"name": f"N{i}", "nodes": [f"U{i}.Y", f"U{i+1}.A"]})
            nets.append({"name": f"N{stages}", "nodes": [f"U{stages}.Y", "R1.P1"]})
            nets.append({"name": "NR", "nodes": ["R1.P2", "U1.A"]})
        else:
            for i in range(1, stages):
                nets.append({"name": f"N{i}", "nodes": [f"U{i}.Y", f"U{i+1}.A"]})
            nets.append({"name": f"N{stages}", "nodes": [f"U{stages}.Y", "U1.A"]})
        return {
            "title": f"Ring_{stages}{'_RES' if with_res else ''}",
            "components": comps,
            "inputs": [],
            "outputs": [{"name": "OUT", "net": f"N{stages}"}],
            "nets": nets,
        }

    def test_p1_01_scc_bistable_vs_oscillator_matrix(self) -> None:
        matrix = [
            (1, False, False),
            (2, False, True),
            (3, False, False),
            (4, False, True),
            (1, True, False),
            (3, True, False),
        ]
        for stages, with_res, expected_conv in matrix:
            with self.subTest(stages=stages, with_res=with_res):
                res = simulator.simulate_netlist(self._build_inv_ring(stages, with_res), mode="comb")
                self.assertEqual(res["converged"], expected_conv, f"stages={stages} res={with_res}: {res}")

    def test_p1_02_sequential_vectors_preserve_4state_x_z(self) -> None:
        nl = {
            "title": "HC74_4State",
            "components": [{"id": "U1A", "chip": "74HC74", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock"}, {"name": "D", "kind": "signal", "default": 0}],
            "outputs": [{"name": "Q", "net": "Q"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
                {"name": "D", "nodes": ["D", "U1A.D"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N", "U1A.CLR_N"]},
                {"name": "Q", "nodes": ["U1A.Q"]},
            ],
        }
        res = simulator.simulate_netlist(nl, mode="seq", vectors=[{"D": 1}, {"D": "X"}, {"D": "Z"}], reset_cycles=0)
        self.assertTrue(res["ok"], res)
        self.assertIn("X", res["waveform"]["D"])
        self.assertIn("Z", res["waveform"]["D"])

    def test_p1_03_varying_stimuli_refuses_autonomous_cycle_and_self_start(self) -> None:
        nl = {
            "title": "HC74_Varying",
            "components": [{"id": "U1A", "chip": "74HC74", "unit": "A"}],
            "inputs": [
                {"name": "CLK", "kind": "clock"},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
                {"name": "D", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Q", "net": "Q"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1A.CLR_N"]},
                {"name": "D", "nodes": ["D", "U1A.D"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N"]},
                {"name": "Q", "nodes": ["U1A.Q"]},
            ],
        }
        vecs = [{"D": v} for v in (0, 1, 1, 0, 1)]
        res = simulator.simulate_netlist(nl, mode="seq", vectors=vecs, reset_cycles=1, check_self_start=True)
        self.assertTrue(res["ok"], res)
        self.assertIsNone(res["cycle_info"]["period"])
        self.assertEqual(res["cycle_info"]["main_cycle"], [])
        self.assertFalse(res["self_start"]["checked"])
        self.assertIsNone(res["self_start"]["is_self_starting"])

    def test_p0_03_and_p1_04_atomic_render_direct_and_snapshot_save(self) -> None:
        import shutil
        import app as app_mod

        port = _find_free_port()
        srv_proc = subprocess.Popen(
            [str(PYTHON_EXE), str(PROJECT_ROOT / "app.py"), "--port", str(port), "--strata-url", app._STRATA_URL],
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        base = f"http://127.0.0.1:{port}"
        try:
            for _ in range(40):
                try:
                    st, _ = _http_json(f"{base}/api/chips", timeout=1.5)
                    if st == 200:
                        break
                except Exception:
                    time.sleep(0.15)
            # First valid render of Full Adder
            st1, r1 = _http_json(f"{base}/api/render_direct", method="POST", payload={"session_id": "atom_t", "netlist": build_full_adder_netlist(), "mode": "comb"})
            self.assertEqual(st1, 200)
            rev1 = r1["netlist_rev"]
            # Bad render_direct (cycles="bad") with Lab 6 must return 400 and NOT bump rev
            st_bad, _ = _http_json(f"{base}/api/render_direct", method="POST", payload={"session_id": "atom_t", "netlist": build_lab6_seqgen_netlist(0), "mode": "seq", "cycles": "bad"})
            self.assertEqual(st_bad, 400)
            # Valid Lab 6 render must bump rev cleanly from rev1 -> rev1 + 1 (proving bad call left session untouched)
            st2, r2 = _http_json(f"{base}/api/render_direct", method="POST", payload={"session_id": "atom_t", "netlist": build_lab6_seqgen_netlist(0), "mode": "seq", "cycles": 16})
            self.assertEqual(st2, 200)
            self.assertEqual(r2["netlist_rev"], rev1 + 1)
        finally:
            srv_proc.terminate()
            try:
                srv_proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                srv_proc.kill()

        # Snapshot save isolation check (lock-free post-snapshot mutation cannot leak into saved files)
        sess = {"id": "snap_t", "messages": [{"role": "user", "content": "hi"}], "artifacts": {"netlist": build_full_adder_netlist(), "wiring": simulator.export_wiring(build_full_adder_netlist())}, "lock": threading.Lock()}
        snap = app_mod._snapshot_session(sess)
        sess["artifacts"]["netlist"]["title"] = "MUTATED_AFTER_SNAP"
        out_dir = Path(app_mod._save_snapshot_to_disk(snap))
        try:
            saved_nl = json.loads((out_dir / "netlist.json").read_text(encoding="utf-8"))
            self.assertNotEqual(saved_nl["title"], "MUTATED_AFTER_SNAP")
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)

    def test_p2_01_svg_text_bbox_collision_audit(self) -> None:
        for name, nl in (
            ("FullAdder", build_full_adder_netlist()),
            ("LFSR3", build_lfsr3_netlist()),
            ("Lab5_Div4", build_lab5_div4_netlist()),
            ("Lab5_RunningLED", build_lab5_running_led_netlist()),
            ("Lab6_x0", build_lab6_seqgen_netlist(0)),
            ("Lab6_x1", build_lab6_seqgen_netlist(1)),
        ):
            with self.subTest(fixture=name):
                self.assertEqual(svg_renderer._audit_layout_overlaps(nl, check_text=True), [])
        wf_svg = svg_renderer.render_waveform_svg({"CLK": [0]}, title="短标题测试", theme="light", meta={"cycles": 1, "reset_cycles": 0})
        self.assertEqual(svg_renderer.audit_svg_text_overlaps(wf_svg), [])


class TestSessionsCompactionAndLimits(unittest.TestCase):
    """Guard 16384 max_tokens, 12 tool rounds + forced wrap-up, folding/compaction, and persistent sessions."""

    def test_limits_and_tool_history_folding(self) -> None:
        import app as app_mod

        self.assertGreaterEqual(app_mod.DEFAULT_MAX_TOKENS, 16384)
        self.assertGreaterEqual(app_mod.MAX_TOOL_ROUNDS, 12)
        self.assertGreaterEqual(app_mod.STREAM_TIMEOUT_S, 360)

        big_nl = json.dumps({"netlist": build_lab6_seqgen_netlist(0)}, ensure_ascii=False)
        self.assertGreater(len(big_nl), 600)
        hist = [
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "simulate_netlist", "arguments": big_nl}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "simulate_netlist", "content": json.dumps({"ok": False, "erc": {"ok": False, "errors": ["e1"]}, "pad": "x" * 1000})},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "simulate_netlist", "arguments": big_nl}}]},
            {"role": "tool", "tool_call_id": "c2", "name": "simulate_netlist", "content": json.dumps({"ok": True, "pad": "y" * 1000})},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c3", "type": "function", "function": {"name": "render_schematic", "arguments": big_nl}}]},
            {"role": "tool", "tool_call_id": "c3", "name": "render_schematic", "content": json.dumps({"ok": True})},
        ]
        folded = app_mod._fold_old_tool_history(hist, keep_recent_tool_turns=2)
        # Oldest tool turn folded; latest 2 untouched; original unmutated
        self.assertIn('"_folded": true', folded[1]["tool_calls"][0]["function"]["arguments"])
        self.assertIn('"_folded": true', folded[2]["content"])
        self.assertEqual(folded[3]["tool_calls"][0]["function"]["arguments"], big_nl)
        self.assertEqual(hist[1]["tool_calls"][0]["function"]["arguments"], big_nl)

        # Deterministic offline compaction fallback
        long_hist = []
        for i in range(6):
            long_hist.append({"role": "user", "content": f"实验问题 {i}: " + ("测试内容" * 30)})
            long_hist.append({"role": "assistant", "content": f"回答 {i}: " + ("设计说明" * 30)})
        compacted, info = app_mod._compact_history_messages(long_hist, {}, keep_tail=4, use_llm=False)
        self.assertTrue(info["compacted"])
        self.assertLess(info["after_tokens"], info["before_tokens"])
        self.assertTrue(compacted[0]["content"].startswith("[历史对话摘要]"))

    def test_persistent_sessions_and_compact_http_api(self) -> None:
        port = _find_free_port()
        srv_proc = subprocess.Popen(
            [str(PYTHON_EXE), str(PROJECT_ROOT / "app.py"), "--port", str(port), "--strata-url", app._STRATA_URL],
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        base = f"http://127.0.0.1:{port}"
        sid = f"ut_sess_{uuid.uuid4().hex[:8]}"
        try:
            for _ in range(40):
                try:
                    st, _ = _http_json(f"{base}/api/chips", timeout=1.5)
                    if st == 200:
                        break
                except Exception:
                    time.sleep(0.15)

            # Save on empty session must fail with HTTP 400 (no deliverable artifact)
            st_empty_save, empty_save_body = _http_json(f"{base}/api/save", method="POST", payload={"session_id": f"{sid}_empty"})
            self.assertEqual(st_empty_save, 400)
            self.assertFalse(empty_save_body["ok"])

            # Create persisted session via /api/render_direct
            st_r, _ = _http_json(
                f"{base}/api/render_direct",
                method="POST",
                payload={"session_id": sid, "netlist": build_full_adder_netlist(), "mode": "comb"},
            )
            self.assertEqual(st_r, 200)

            # List sessions -> must include sid
            st_l, listed = _http_json(f"{base}/api/sessions")
            self.assertEqual(st_l, 200)
            self.assertIn(sid, [s["id"] for s in listed["sessions"]])

            # Fetch single session -> must restore netlist + svg
            st_g, got = _http_json(f"{base}/api/sessions/{sid}")
            self.assertEqual(st_g, 200)
            self.assertTrue(got["session"]["artifacts"]["svg"].startswith("<svg"))

            # Reject path traversal / bad chars
            st_bad, _ = _http_json(f"{base}/api/sessions/..evil")
            self.assertEqual(st_bad, 400)

            # Compact endpoint (short session -> ok=True, compacted=False)
            st_c, comp = _http_json(f"{base}/api/compact", method="POST", payload={"session_id": sid, "use_llm": False})
            self.assertEqual(st_c, 200)
            self.assertTrue(comp["ok"])

            # Delete session -> file & listing removed
            req = urllib.request.Request(f"{base}/api/sessions/{sid}", method="DELETE")
            with NO_PROXY_OPENER.open(req, timeout=5.0) as resp:
                del_res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(del_res["ok"])
            self.assertTrue(del_res["deleted"])
            st_l2, listed2 = _http_json(f"{base}/api/sessions")
            self.assertNotIn(sid, [s["id"] for s in listed2["sessions"]])
        finally:
            srv_proc.terminate()
            try:
                srv_proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                srv_proc.kill()
            if srv_proc.stdout:
                srv_proc.stdout.close()
            if srv_proc.stderr:
                srv_proc.stderr.close()
            # Ensure no leftover test session file
            sfile = PROJECT_ROOT / "outputs" / "sessions" / f"{sid}.json"
            if sfile.exists():
                sfile.unlink()

    def test_round_exhaustion_runs_forced_summary_instead_of_silent_stop(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        mock_port = _find_free_port()
        app_port = _find_free_port()
        call_counter = {"n": 0}

        class MockStrataHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if self.path == "/v1/models":
                    raw = json.dumps({"data": [{"id": "mock-qwen4"}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                call_counter["n"] += 1
                has_tools = bool(body.get("tools"))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if has_tools:
                    # Keep returning a tool call to exhaust MAX_TOOL_ROUNDS
                    chunk = {
                        "choices": [{
                            "delta": {
                                "tool_calls": [{
                                    "index": 0,
                                    "id": f"tc_{call_counter['n']}",
                                    "function": {"name": "list_lab_templates", "arguments": "{}"},
                                }]
                            },
                            "finish_reason": "tool_calls",
                        }]
                    }
                else:
                    # Final tool-free wrap-up completion
                    chunk = {
                        "choices": [{
                            "delta": {"content": "已达轮次上限，这是自动生成的阶段总结。"},
                            "finish_reason": "stop",
                        }]
                    }
                self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n".encode("utf-8"))
                self.wfile.flush()

        mock_srv = ThreadingHTTPServer(("127.0.0.1", mock_port), MockStrataHandler)
        mock_thread = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        mock_thread.start()

        app_proc = subprocess.Popen(
            [str(PYTHON_EXE), str(PROJECT_ROOT / "app.py"), "--port", str(app_port), "--strata-url", f"http://127.0.0.1:{mock_port}"],
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        sid = f"ut_wrap_{uuid.uuid4().hex[:8]}"
        try:
            for _ in range(40):
                try:
                    st, _ = _http_json(f"http://127.0.0.1:{app_port}/api/health", timeout=1.5)
                    if st == 200:
                        break
                except Exception:
                    time.sleep(0.15)

            req = urllib.request.Request(
                f"http://127.0.0.1:{app_port}/api/chat",
                data=json.dumps({"message": "测试轮次耗尽总结", "session_id": sid, "reasoning_effort": "low"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with NO_PROXY_OPENER.open(req, timeout=20.0) as resp:
                raw_sse = resp.read().decode("utf-8")

            self.assertIn("event: notice", raw_sse)
            self.assertTrue(
                ("重放相同工具" in raw_sse) or ("安全保护上限" in raw_sse),
                f"Expected replay/safety circuit-breaker notice, got: {raw_sse[:400]}",
            )
            self.assertIn("运行已暂停", raw_sse)
            self.assertIn("event: done", raw_sse)
        finally:
            app_proc.terminate()
            try:
                app_proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                app_proc.kill()
            if app_proc.stdout:
                app_proc.stdout.close()
            if app_proc.stderr:
                app_proc.stderr.close()
            mock_srv.shutdown()
            mock_srv.server_close()
            sfile = PROJECT_ROOT / "outputs" / "sessions" / f"{sid}.json"
            if sfile.exists():
                sfile.unlink()

    def test_empty_reply_after_thinking_auto_recovers_and_budget_sent(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        mock_port = _find_free_port()
        app_port = _find_free_port()
        seen_bodies: list[dict[str, Any]] = []

        class MockEmptyRecoverHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if self.path == "/v1/models":
                    raw = json.dumps({"data": [{"id": "mock-qwen4"}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                seen_bodies.append(body)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if len(seen_bodies) == 1:
                    c1 = {"choices": [{"delta": {"reasoning_content": "thinking hard..."}, "finish_reason": None}]}
                    c2 = {"choices": [{"delta": {}, "finish_reason": "stop"}]}
                    self.wfile.write(
                        f"data: {json.dumps(c1)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n".encode("utf-8")
                    )
                else:
                    c1 = {"choices": [{"delta": {"content": "已恢复并给出中文设计结论。"}, "finish_reason": "stop"}]}
                    self.wfile.write(f"data: {json.dumps(c1, ensure_ascii=False)}\n\ndata: [DONE]\n\n".encode("utf-8"))
                self.wfile.flush()

        mock_srv = ThreadingHTTPServer(("127.0.0.1", mock_port), MockEmptyRecoverHandler)
        threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
        app_proc = subprocess.Popen(
            [str(PYTHON_EXE), str(PROJECT_ROOT / "app.py"), "--port", str(app_port), "--strata-url", f"http://127.0.0.1:{mock_port}"],
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        sid = f"ut_empty_{uuid.uuid4().hex[:8]}"
        try:
            for _ in range(40):
                try:
                    st, _ = _http_json(f"http://127.0.0.1:{app_port}/api/health", timeout=1.5)
                    if st == 200:
                        break
                except Exception:
                    time.sleep(0.15)
            req = urllib.request.Request(
                f"http://127.0.0.1:{app_port}/api/chat",
                data=json.dumps({"message": "测试空回复恢复", "session_id": sid, "reasoning_effort": "high"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with NO_PROXY_OPENER.open(req, timeout=20.0) as resp:
                raw_sse = resp.read().decode("utf-8")

            self.assertEqual(len(seen_bodies), 2)
            self.assertNotIn("temperature", seen_bodies[0])
            self.assertEqual(seen_bodies[0].get("reasoning_budget_tokens"), 8192)
            self.assertIn("event: session_updated", raw_sse)
            self.assertIn("event: round_start", raw_sse)
            self.assertIn("event: metrics", raw_sse)
            self.assertIn("event: notice", raw_sse)
            self.assertIn("空回复", raw_sse)
            self.assertIn("已恢复并给出中文设计结论", raw_sse)
            self.assertNotIn("绝不静默中断", raw_sse)
            html_txt = WEB_INDEX.read_text(encoding="utf-8")
            for marker in ("userPinnedBottom", "scrollState", "chat-list", "jumpBottomBtn", "overflow-anchor: none", "tag-think", "tag-tool", "compaction-divider", "batch-draft", "upsertSessionItem", "/api/inventory", "/api/chips/custom", "/api/chips/notes", "/api/templates/custom", "/api/chat/stop", "sidebar-left", "splitterLeft", "dla_left_width", "dla_right_width", "slash-menu", "showConfirm", "formatDuration", "process-fold", "telemetryBar", "/api/heartbeat", "/api/bye"):
                self.assertIn(marker, html_txt)
        finally:
            app_proc.terminate()
            try:
                app_proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                app_proc.kill()
            if app_proc.stdout:
                app_proc.stdout.close()
            if app_proc.stderr:
                app_proc.stderr.close()
            mock_srv.shutdown()
            mock_srv.server_close()
            sfile = PROJECT_ROOT / "outputs" / "sessions" / f"{sid}.json"
            if sfile.exists():
                sfile.unlink()

    def test_stray_tool_marker_strip_and_auto_shutdown_on_bye(self) -> None:
        import app as app_mod

        self.assertEqual(
            app_mod._strip_stray_tool_markers("先核对引脚。<tool_call>><tool_call>>再设计网表。</tool_call>"),
            "先核对引脚。再设计网表。",
        )

        port = _find_free_port()
        marker_file = PROJECT_ROOT / f"_ut_strata_stop_{uuid.uuid4().hex[:6]}.txt"
        lease_file_tmp = PROJECT_ROOT / "outputs" / f"_ut_bye_lease_{uuid.uuid4().hex[:6]}.json"
        if os.name == "nt":
            fake_cmd = PROJECT_ROOT / f"_ut_fake_strata_{uuid.uuid4().hex[:6]}.cmd"
            fake_cmd.write_bytes(f'@echo off\r\necho %1 %2 > "{marker_file}"\r\n'.encode("ascii"))
        else:
            fake_cmd = PROJECT_ROOT / f"_ut_fake_strata_{uuid.uuid4().hex[:6]}.sh"
            fake_cmd.write_text(f'#!/bin/sh\necho "$1 $2" > "{marker_file}"\n', encoding="utf-8")
            os.chmod(fake_cmd, 0o755)
        child_env = dict(os.environ)
        child_env["DLA_STRATA_LEASE_FILE"] = str(lease_file_tmp)
        srv_proc = subprocess.Popen(
            [
                str(PYTHON_EXE),
                str(PROJECT_ROOT / "app.py"),
                "--port",
                str(port),
                "--strata-url", app._STRATA_URL,
                "--auto-shutdown",
                "--idle-grace",
                "10",
                "--bye-grace",
                "2",
                "--stop-strata-cmd",
                str(fake_cmd),
            ],
            cwd=str(PROJECT_ROOT),
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        base = f"http://127.0.0.1:{port}"
        try:
            for _ in range(40):
                try:
                    st, _ = _http_json(f"{base}/api/live", timeout=1.5)
                    if st == 200:
                        break
                except Exception:
                    time.sleep(0.15)
            st_hb, _ = _http_json(f"{base}/api/heartbeat", method="POST", payload={"tab_id": "t1"})
            self.assertEqual(st_hb, 200)
            # First bye -> enter idle_grace, then /api/activate cancels shutdown!
            st_bye0, _ = _http_json(f"{base}/api/bye", method="POST", payload={"tab_id": "t1"})
            self.assertEqual(st_bye0, 200)
            st_act, act_body = _http_json(f"{base}/api/activate", method="POST", payload={"lease_seconds": 5})
            self.assertEqual(st_act, 200)
            self.assertTrue(act_body.get("activated"))
            time.sleep(2.5)
            # Must still be alive after activate cancelled bye grace!
            st_live2, live_body2 = _http_json(f"{base}/api/live", timeout=1.5)
            self.assertEqual(st_live2, 200)
            self.assertTrue(live_body2.get("alive"))
            # Wait for 5s activate lease to expire, then bye cleanly -> auto-shutdown & stop Strata!
            time.sleep(3.0)
            st_hb2, _ = _http_json(f"{base}/api/heartbeat", method="POST", payload={"tab_id": "t2"})
            self.assertEqual(st_hb2, 200)
            st_bye, _ = _http_json(f"{base}/api/bye", method="POST", payload={"tab_id": "t2"})
            self.assertEqual(st_bye, 200)
            rc = srv_proc.wait(timeout=15.0)
            self.assertEqual(rc, 0)
            self.assertTrue(marker_file.is_file(), "Expected --stop-strata-cmd to execute on auto-shutdown")
            self.assertEqual(marker_file.read_text(encoding="ascii").strip(), "stop 128k")
        finally:
            if srv_proc.poll() is None:
                srv_proc.kill()
            if srv_proc.stdout:
                srv_proc.stdout.close()
            if srv_proc.stderr:
                srv_proc.stderr.close()
            for tmp_p in (marker_file, fake_cmd, lease_file_tmp):
                if tmp_p.exists():
                    tmp_p.unlink()

    def test_batch_lookup_patch_netlist_grouped_erc_and_validated_render(self) -> None:
        import app as app_mod

        sess = {"id": "patch_t", "lock": threading.Lock(), **app_mod._new_session_fields()}

        # 1. Batch lookup_chip (list + comma-separated) returns compact pinouts and never gets folded
        lres, _, lmeta = app_mod._execute_tool("lookup_chip", {"queries": ["74HC04", "74HC00"], "query": "74HC86, 74HC04"}, sess)
        self.assertTrue(lres["ok"])
        names = [c["name"] for c in lres["chips"]]
        self.assertEqual(names, ["74HC04", "74HC00", "74HC86"])
        self.assertTrue(lmeta["progress"])
        # Repeat query still returns full compact pinouts, marks progress=False
        lres2, _, lmeta2 = app_mod._execute_tool("lookup_chip", {"query": "74HC04"}, sess)
        self.assertTrue(lres2["ok"])
        self.assertFalse(lmeta2["progress"])
        self.assertIn("note", lres2)

        # Ensure _fold_old_tool_history preserves lookup_chip results untouched
        big_lookup = json.dumps(lres, ensure_ascii=False) + (" " * 900)
        hist = [
            {"role": "user", "content": "design"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "l1", "type": "function", "function": {"name": "lookup_chip", "arguments": '{"query":"74HC04"}'}}]},
            {"role": "tool", "tool_call_id": "l1", "name": "lookup_chip", "content": big_lookup},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "l2", "type": "function", "function": {"name": "list_lab_templates", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "l2", "name": "list_lab_templates", "content": "{}"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "l3", "type": "function", "function": {"name": "list_lab_templates", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "l3", "name": "list_lab_templates", "content": "{}"},
        ]
        folded = app_mod._fold_old_tool_history(hist, keep_recent_tool_turns=1)
        self.assertEqual(folded[2]["content"], big_lookup)

        # 2. MISSING_NETS early check saves component draft without bogus converged=True
        mres, _, _ = app_mod._execute_tool(
            "simulate_netlist",
            {
                "netlist": {
                    "title": "InvDraft",
                    "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                    "inputs": [{"name": "A", "kind": "signal"}],
                    "outputs": [{"name": "Y", "net": "Y"}],
                    "nets": [],
                }
            },
            sess,
        )
        self.assertFalse(mres["ok"])
        self.assertEqual(mres["code"], "MISSING_NETS")
        self.assertFalse(mres["simulated"])
        self.assertNotIn("converged", mres)
        rev1 = mres["netlist_rev"]

        # 3. Parameterless render_schematic MUST fail with VALIDATION_REQUIRED before passing sim
        rblock, _, _ = app_mod._execute_tool("render_schematic", {}, sess)
        self.assertFalse(rblock["ok"])
        self.assertEqual(rblock["code"], "VALIDATION_REQUIRED")

        # 4. Stale base_rev rejected
        stale, _, _ = app_mod._execute_tool("patch_netlist", {"base_rev": rev1 + 99, "connect": [{"net": "A", "nodes": ["A"]}]}, sess)
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["code"], "STALE_REVISION")

        # 5. Incremental patch_netlist connects nets and passes ERC
        pres, _, pmeta = app_mod._execute_tool(
            "patch_netlist",
            {
                "base_rev": rev1,
                "connect": [
                    {"net": "A", "nodes": ["A", "U1A.A"]},
                    {"net": "Y", "nodes": ["U1A.Y"]},
                ],
                "validate": "erc",
            },
            sess,
        )
        self.assertTrue(pres["ok"], pres)
        self.assertTrue(pmeta["erc_ok"])
        self.assertGreater(pres["netlist_rev"], rev1)

        # 6. get_netlist_state reports current rev & ERC PASS
        st_res, _, _ = app_mod._execute_tool("get_netlist_state", {"include_nets": False}, sess)
        self.assertTrue(st_res["ok"])
        self.assertTrue(st_res["erc"]["ok"])
        self.assertEqual(st_res["nets_count"], 2)

        # 7. Zero-arg simulate_netlist validates the patched draft
        sres, _, smeta = app_mod._execute_tool("simulate_netlist", {"mode": "comb"}, sess)
        self.assertTrue(sres["ok"], sres)
        self.assertTrue(sres["simulated"])
        self.assertTrue(smeta["ok"])

        # 8. Zero-arg render_schematic now renders the validated draft cleanly without re-sending JSON
        rres, rart, _ = app_mod._execute_tool("render_schematic", {}, sess)
        self.assertTrue(rres["ok"], rres)
        self.assertTrue(rres["reused_cached_sim"])
        self.assertTrue(rart and rart["svg"].startswith("<svg"))

        # 9. Grouped ERC merges per-pin floating inputs by component
        grouped = app_mod._group_erc_errors([
            "CMOS输入悬空(Floating Input): U1.D0 (74HC191 第15脚) 未连接任何网络",
            "CMOS输入悬空(Floating Input): U1.D1 (74HC191 第1脚) 未连接任何网络",
            "CMOS输入悬空(Floating Input): U2.CLK (74HC191 第14脚) 未连接任何网络",
        ])
        self.assertEqual(len(grouped), 2)
        self.assertIn("U1(74HC191, 2脚): D0, D1", grouped[0])
        self.assertIn("U2(74HC191, 1脚): CLK", grouped[1])

        # 10. General sequential diagnostics (circuit-agnostic stuck/range/transition reporting)
        #     and no hardcoded timer BCD formula leaked into global SYSTEM_PROMPT
        self.assertNotIn("H3 & H1", prompts.get_system_prompt())
        div4_sim = simulator.simulate_netlist(build_lab5_div4_netlist(), mode="seq", cycles=8, reset_cycles=1)
        div4_erc = simulator.check_erc(build_lab5_div4_netlist())
        compact_seq = app_mod._compact_sim_for_llm(div4_sim, div4_erc)
        self.assertIn("diagnostics", compact_seq)
        diag = compact_seq["diagnostics"]
        self.assertEqual(diag["unique_states_count"], 4)
        self.assertNotIn("stuck_outputs", diag)
        self.assertIn("reg_stats", diag)
        self.assertTrue(all(v["toggles"] > 0 for v in diag["reg_stats"].values()))

    def test_inventory_custom_chips_notes_templates_and_lockfree_sidebar(self) -> None:
        import app as app_mod
        import user_store

        # 1. Dynamic chip overview reflects inventory & explicit capability boundaries
        ov = prompts.build_chip_overview()
        self.assertIn("74HC191(限2片", ov)
        self.assertIn("无原生 BCD/十进制计数器", ov)

        # 2. Physical inventory counts multi-unit U1A+U1B as 1 package, rejects 3 packages (> limit 2)
        over_nl = {
            "title": "OverInv",
            "components": [
                {"id": "U1A", "chip": "74HC74", "unit": "A"},
                {"id": "U2A", "chip": "74HC74", "unit": "A"},
                {"id": "U3A", "chip": "74HC74", "unit": "A"},
            ],
            "inputs": [],
            "outputs": [],
            "nets": [],
        }
        inv = simulator.check_inventory(over_nl, inventory_limits={"74HC74": 2})
        self.assertFalse(inv["ok"])
        self.assertEqual(inv["violations"][0]["required_packages"], 3)
        self.assertEqual(inv["violations"][0]["minimum_if_repacked"], 2)
        self.assertTrue(inv["violations"][0]["repack_can_fix"])

        # patch_netlist blocks over-inventory commit & separates partial-draft ok=True from ERC FAIL
        sess = {"id": "inv_t", "lock": threading.Lock(), **app_mod._new_session_fields()}
        sess["inventory_overrides"] = {"74HC74": 2}
        p_over, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"add_components": over_nl["components"], "validate": "erc"},
            sess,
            enforce_inventory=True,
        )
        self.assertFalse(p_over["ok"])
        self.assertEqual(p_over["code"], "INVENTORY_EXCEEDED")
        self.assertFalse(p_over["applied"])

        p_ok, _, p_meta = app_mod._execute_tool(
            "patch_netlist",
            {"add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}], "validate": "erc"},
            sess,
            enforce_inventory=True,
        )
        self.assertTrue(p_ok["ok"])
        self.assertTrue(p_ok["applied"])
        self.assertEqual(p_ok["draft_status"], "incomplete")
        self.assertFalse(p_ok["erc"]["ok"])
        self.assertTrue(p_meta["ok"])

        # 3. Lock-free _list_saved_sessions NEVER blocks while sess['lock'] is held
        sid_lf = f"ut_lf_{uuid.uuid4().hex[:6]}"
        s_lf = app_mod._get_session(sid_lf)
        try:
            with s_lf["lock"]:
                s_lf["messages"] = [{"role": "user", "content": "lockfree test"}]
                snap_lf = app_mod._snapshot_session(s_lf)
                app_mod._update_session_index(sid_lf, snap_lf)
                # Calling _list_saved_sessions WHILE holding s_lf["lock"] must NOT deadlock!
                listed = app_mod._list_saved_sessions()
                self.assertIn(sid_lf, [x["id"] for x in listed])
        finally:
            app_mod._delete_session(sid_lf)

        # 4. Custom chips (pinout-only vs declarative truth_table) + notes + custom templates
        pin_chip_name = f"UT_PIN_{uuid.uuid4().hex[:5].upper()}"
        tt_chip_name = f"UT_TT_{uuid.uuid4().hex[:5].upper()}"
        note_entry = None
        tpl_saved = None
        try:
            user_store.save_custom_chip({
                "name": pin_chip_name,
                "category": "custom",
                "package_pins": 8,
                "vcc_pin": 8,
                "gnd_pin": 4,
                "units": {"A": {"IN": {"pin": 1, "dir": "in"}, "OUT": {"pin": 2, "dir": "out"}}},
            }, set(chips.CHIPS.keys()))
            self.assertIsNotNone(chips.get_chip(pin_chip_name))
            self.assertIn(pin_chip_name, prompts.build_chip_overview())
            sim_un = simulator.simulate_netlist({
                "title": "PinOnly",
                "components": [{"id": "U1", "chip": pin_chip_name, "unit": "A"}],
                "inputs": [{"name": "A", "kind": "signal"}],
                "outputs": [{"name": "Y", "net": "Y"}],
                "nets": [{"name": "A", "nodes": ["A", "U1.IN"]}, {"name": "Y", "nodes": ["U1.OUT"]}],
            }, mode="comb")
            self.assertFalse(sim_un["ok"])
            self.assertEqual(sim_un["code"], "SIM_UNSUPPORTED_CHIP")

            user_store.save_custom_chip({
                "name": tt_chip_name,
                "category": "gate",
                "package_pins": 8,
                "vcc_pin": 8,
                "gnd_pin": 4,
                "units": {"A": {"A": {"pin": 1, "dir": "in"}, "Y": {"pin": 2, "dir": "out"}}},
                "truth_table": [{"in": {"A": 0}, "out": {"Y": 1}}, {"in": {"A": 1}, "out": {"Y": 0}}],
            }, set(chips.CHIPS.keys()))
            sim_tt = simulator.simulate_netlist({
                "title": "TTCustom",
                "components": [{"id": "U1", "chip": tt_chip_name, "unit": "A"}],
                "inputs": [{"name": "A", "kind": "signal"}],
                "outputs": [{"name": "Y", "net": "Y"}],
                "nets": [{"name": "A", "nodes": ["A", "U1.A"]}, {"name": "Y", "nodes": ["U1.Y"]}],
            }, mode="comb")
            self.assertTrue(sim_tt["ok"], sim_tt)
            self.assertEqual({r["inputs"]["A"]: r["outputs"]["Y"] for r in sim_tt["truth_table"]}, {0: 1, 1: 0})

            # Notes: pending does NOT appear in approved lookup until approved
            note_entry = user_store.add_chip_note("74HC04", "测试待审避坑笔记", source="agent", status="pending")
            self.assertNotIn("测试待审避坑笔记", user_store.get_approved_notes_for_chip("74HC04"))
            user_store.approve_chip_note("74HC04", note_entry["id"])
            self.assertIn("测试待审避坑笔记", user_store.get_approved_notes_for_chip("74HC04"))

            # Custom template Markdown import
            imported = user_store.import_templates_from_text("# 实验十：测试模板\n芯片：74HC04, 74HC00\n搭建测试逻辑\n约定：零悬空")
            tpl_saved = imported[0]
            self.assertIn(tpl_saved["id"], [t["id"] for t in prompts.get_all_lab_templates()])
        finally:
            user_store.delete_custom_chip(pin_chip_name)
            user_store.delete_custom_chip(tt_chip_name)
            if note_entry:
                user_store.delete_chip_note("74HC04", note_entry["id"])
            if tpl_saved:
                user_store.delete_custom_template(tpl_saved["id"])

    def test_session_inventory_override_priority_compaction_and_dynamic_placeholder(self) -> None:
        import app as app_mod
        import user_store

        # 1. Deterministic extractor handles real chip quantity declarations cleanly
        ex1 = app_mod._extract_session_inventory_from_message("我手头有 4 片 74HC191 和 4 片 74HC48，设计 12 小时计时器")
        self.assertTrue(ex1["matched"])
        self.assertEqual(ex1["overrides"].get("74HC191"), 4)
        self.assertEqual(ex1["overrides"].get("74HC48"), 4)

        ex2 = app_mod._extract_session_inventory_from_message("74HC191 和 74HC48 各有 5 片，74HC74 数量不限，不要用 74HC161")
        self.assertTrue(ex2["matched"])
        self.assertEqual(ex2["overrides"].get("74HC191"), 5)
        self.assertEqual(ex2["overrides"].get("74HC48"), 5)
        self.assertIsNone(ex2["overrides"].get("74HC74"))
        self.assertEqual(ex2["overrides"].get("74HC161"), 0)

        ex3 = app_mod._extract_session_inventory_from_message("本次所有芯片数量不限，请自由设计")
        self.assertTrue(ex3["matched"])
        self.assertTrue(ex3["has_default_ic"])
        self.assertIsNone(ex3["default_ic_limit"])

        # 2. Zero false positives on circuit parameters (hours / clock / frequency / bit-width)
        ex_clean = app_mod._extract_session_inventory_from_message(
            "用74HC191等芯片设计12小时计时器（显示到分钟），00:00-11:59，2.5分频，3位LFSR，4路流水灯"
        )
        self.assertFalse(ex_clean["matched"], f"Unexpected false-positive extraction: {ex_clean}")

        # 3. Session override strictly beats global inventory in check_inventory, lookup_chip & system prompt
        #    while leaving global data/inventory.json untouched!
        global_before = user_store.load_inventory_overrides()
        sess = {"id": "sess_ov_t", "lock": threading.Lock(), **app_mod._new_session_fields()}
        three_191 = [
            {"id": "U1", "chip": "74HC191", "unit": "A"},
            {"id": "U2", "chip": "74HC191", "unit": "A"},
            {"id": "U3", "chip": "74HC191", "unit": "A"},
        ]
        # Before override -> blocked by global default limit of 2
        p_blocked, _, _ = app_mod._execute_tool("patch_netlist", {"add_components": three_191, "validate": "erc"}, sess)
        self.assertFalse(p_blocked["ok"])
        self.assertEqual(p_blocked["code"], "INVENTORY_EXCEEDED")

        # LLM must NEVER be allowed to self-authorize higher inventory via set_session_inventory!
        self.assertNotIn("set_session_inventory", prompts.VALID_TOOL_NAMES)
        cheat_res, _, _ = app_mod._execute_tool(
            "set_session_inventory",
            {"overrides": {"74HC191": 4}},
            sess,
        )
        self.assertFalse(cheat_res["ok"])
        self.assertEqual(cheat_res.get("code"), "INVENTORY_USER_ONLY")
        self.assertEqual(sess["inventory_overrides"], {})

        # Apply session override strictly from user-authored message extraction -> now allowed!
        updated_ov, _ = app_mod._apply_session_inventory_updates(sess, overrides=ex1["overrides"])
        self.assertEqual(updated_ov["74HC191"], 4)
        self.assertEqual(user_store.load_inventory_overrides(), global_before)

        p_allowed, _, _ = app_mod._execute_tool("patch_netlist", {"add_components": three_191, "validate": "erc"}, sess)
        self.assertTrue(p_allowed["ok"], p_allowed)
        self.assertTrue(p_allowed["applied"])

        # lookup_chip and system prompt both reflect the session override (never mislead back to 2!)
        l_res, _, _ = app_mod._execute_tool("lookup_chip", {"queries": ["74HC191"]}, sess)
        self.assertEqual(l_res["chips"][0]["max_qty"], 4)
        self.assertEqual(l_res["chips"][0].get("qty_source"), "session_override")
        sp_ov = prompts.get_system_prompt(session_overrides=sess["inventory_overrides"])
        self.assertIn("74HC191(本次限4片", sp_ov)
        self.assertIn("本会话用户指定芯片数量", sp_ov)

        # 4. Compaction pins session inventory overrides verbatim so long contexts NEVER forget them
        long_hist = [
            {"role": "user", "content": "我有4片74HC191和4片74HC48，设计12小时计时器"},
            {"role": "assistant", "content": "好的，按4片74HC191设计"},
            {"role": "user", "content": "继续搭建分钟级"},
            {"role": "assistant", "content": "已完成分钟级"},
            {"role": "user", "content": "继续搭建小时级"},
            {"role": "assistant", "content": "已完成小时级"},
        ]
        comp_hist, comp_info = app_mod._compact_history_messages(
            long_hist,
            {},
            keep_tail=2,
            use_llm=False,
            session_inventory_overrides=sess["inventory_overrides"],
        )
        self.assertTrue(comp_info["compacted"])
        self.assertIn("74HC191 限 4 片", comp_hist[0]["content"])
        self.assertIn("74HC48 限 4 片", comp_hist[0]["content"])
        self.assertEqual(comp_hist[0].get("kind"), "compaction_summary")

        # 5. Session persistence round-trip preserves inventory_overrides
        sid_rt = f"ut_ov_{uuid.uuid4().hex[:6]}"
        s_rt = app_mod._get_session(sid_rt)
        try:
            with s_rt["lock"]:
                s_rt["messages"] = [{"role": "user", "content": "我有4片74HC191"}]
                s_rt["inventory_overrides"] = {"74HC191": 4}
                snap_rt = app_mod._snapshot_session(s_rt)
            app_mod._persist_session_snapshot(sid_rt, snap_rt)
            reloaded = app_mod._load_session_from_disk(sid_rt)
            self.assertIsNotNone(reloaded)
            self.assertEqual(reloaded["inventory_overrides"], {"74HC191": 4})
        finally:
            app_mod._delete_session(sid_rt)

        # 6. Frontend includes dynamic composer placeholder updater + session_inventory SSE handling
        html_src = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("updateComposerPlaceholder", html_src)
        self.assertIn("session_inventory", html_src)

    def test_reset_guard_checkpoints_structured_conflicts_and_turn_history(self) -> None:
        import app as app_mod

        # 1. MSI-first general principle in prompt (without single-problem hardcoding)
        sp = prompts.get_system_prompt()
        self.assertIn("中规模集成功能器件", sp)
        self.assertIn("restore_draft", sp)
        self.assertNotIn("H3 & H1", sp)

        # 2. Hard ERC errors placed FIRST before floating inputs so conflicts are never truncated
        errs = [
            f"CMOS输入悬空(Floating Input): U{i}A.A (74HC04 第1脚) 未连接任何网络" for i in range(1, 30)
        ] + ["引脚 U1A.A 被错误地同时接到不同网络: N1 与 N2"]
        grouped = app_mod._group_erc_errors(errs, max_items=10)
        self.assertIn("同时接到不同网络", grouped[0])

        # 3. Build a mature draft (12 gates, 8 clean nets); verify P0 rejects creating PIN_MULTIPLE_NETS via connect,
        #    and also test legacy pre-existing conflict inspection + RESET_BLOCKED on a 9-net draft!
        sess = {"id": "guard_t", "lock": threading.Lock(), **app_mod._new_session_fields()}
        sess["inventory_overrides"] = {"__ALL_IC__": None}
        comps = [{"id": f"U{i}A", "chip": "74HC04", "unit": "A"} for i in range(1, 13)]
        conns = [{"net": f"N{i}", "nodes": [f"U{i}A.Y", f"U{i+1}A.A"]} for i in range(1, 9)]
        p1_bad, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"add_components": comps, "connect": [*conns, {"net": "N_CONFLICT", "nodes": ["U2A.A"]}], "validate": "erc"},
            sess,
        )
        self.assertFalse(p1_bad["ok"])
        self.assertEqual(p1_bad.get("code"), "PIN_CONFLICT_IN_PATCH")
        self.assertIn("PIN_CONFLICT_IN_PATCH", p1_bad["error"])

        p1, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"add_components": comps, "connect": conns, "validate": "erc"},
            sess,
        )
        self.assertTrue(p1["ok"])
        # Inject a legacy pre-existing PIN_MULTIPLE_NETS conflict directly into draft to test conflict inspection & RESET_BLOCKED
        sess["draft_netlist"]["nets"].append({"name": "N_CONFLICT", "nodes": ["U2A.A"]})
        rev1 = p1["netlist_rev"]

        # Focused get_netlist_state returns conflict_nets even with include_nets=False, and supports net_names filter
        st1, _, _ = app_mod._execute_tool("get_netlist_state", {"include_nets": False}, sess)
        self.assertTrue(st1["conflict_nets"])
        self.assertEqual(st1["erc"]["conflicts"][0]["code"], "PIN_MULTIPLE_NETS")
        st_filt, _, _ = app_mod._execute_tool("get_netlist_state", {"net_names": ["N_CONFLICT"]}, sess)
        self.assertEqual(len(st_filt["nets"]), 1)
        self.assertEqual(st_filt["nets"][0]["name"], "N_CONFLICT")

        # 4. Unprotected reset_draft on mature draft is BLOCKED; stale base_rev is also rejected on reset_draft!
        r_stale, _, _ = app_mod._execute_tool("patch_netlist", {"reset_draft": True, "base_rev": rev1 + 99}, sess)
        self.assertFalse(r_stale["ok"])
        self.assertEqual(r_stale["code"], "STALE_REVISION")

        r_blk, _, _ = app_mod._execute_tool("patch_netlist", {"reset_draft": True, "base_rev": rev1}, sess)
        self.assertFalse(r_blk["ok"])
        self.assertEqual(r_blk["code"], "RESET_BLOCKED")
        self.assertTrue(r_blk.get("conflicts"))
        self.assertEqual(len(sess["draft_netlist"]["nets"]), 9)  # untouched!

        # 5. Confirmed reset saves checkpoint, succeeds once, then 2nd reset in same turn hits RESET_LIMIT_REACHED
        r_ok, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {
                "reset_draft": True,
                "base_rev": rev1,
                "confirm_discard_rev": rev1,
                "reset_reason": "切换为集成计数器架构",
                "add_components": comps,
                "connect": conns[:8],
                "validate": "erc",
            },
            sess,
        )
        self.assertTrue(r_ok["ok"], r_ok)
        self.assertEqual(len(sess["draft_checkpoints"]), 1)
        self.assertEqual(sess["draft_checkpoints"][0]["rev"], rev1)
        rev2 = r_ok["netlist_rev"]

        r_lim, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {
                "reset_draft": True,
                "base_rev": rev2,
                "confirm_discard_rev": rev2,
                "reset_reason": "再次重置",
            },
            sess,
        )
        self.assertFalse(r_lim["ok"])
        self.assertEqual(r_lim["code"], "RESET_LIMIT_REACHED")

        # 6. restore_draft brings back the saved checkpoint rev1 cleanly
        rest_res, _, _ = app_mod._execute_tool("restore_draft", {"rev": rev1}, sess)
        self.assertTrue(rest_res["ok"], rest_res)
        self.assertEqual(rest_res["restored_from_rev"], rev1)
        self.assertEqual(rest_res["nets_count"], 9)

        # 7. disconnect case-insensitive matching & unmatched reporting
        d_res, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"disconnect": [{"net": "n_conflict", "nodes": ["u2a.a", "NO_SUCH.PIN"]}], "validate": "erc"},
            sess,
        )
        self.assertTrue(d_res["ok"], d_res)
        self.assertEqual(d_res["erc"]["conflict_count"], 0)
        self.assertIn("N_CONFLICT:NO_SUCH.PIN", d_res["patch_changed"].get("unmatched_disconnects") or [])

        # 8. simulate_netlist on incomplete draft with 0 conflicts returns incomplete_unsimulated
        sim_inc, _, sim_inc_meta = app_mod._execute_tool("simulate_netlist", {"mode": "comb"}, sess)
        self.assertFalse(sim_inc["ok"])
        self.assertFalse(sim_inc["simulated"])
        self.assertEqual(sim_inc.get("draft_status"), "incomplete_unsimulated")
        self.assertEqual(sim_inc_meta.get("draft_status"), "incomplete_unsimulated")

        # 9. Compaction pins factual engineering checkpoint & session persistence keeps turn_history + round_telemetry
        banner = app_mod._format_draft_checkpoint_banner(
            sess["draft_netlist"],
            sess["artifacts"],
            netlist_rev=sess["netlist_rev"],
            validated_rev=-1,
        )
        self.assertIn("尚未通过仿真验证", banner)
        comp_h, comp_i = app_mod._compact_history_messages(
            [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"}] * 4,
            sess["artifacts"],
            keep_tail=2,
            use_llm=False,
            draft_checkpoint_banner=banner,
        )
        self.assertTrue(comp_i["compacted"])
        self.assertIn("尚未通过仿真验证", comp_h[0]["content"])

        sid_th = f"ut_th_{uuid.uuid4().hex[:6]}"
        s_th = app_mod._get_session(sid_th)
        try:
            with s_th["lock"]:
                s_th["messages"] = [
                    {"role": "user", "content": "测试耗时", "turn_id": "t_abc"},
                    {"role": "assistant", "content": "完成", "turn_id": "t_abc"},
                ]
                s_th["turn_history"] = [
                    {"turn_id": "t_abc", "elapsed_s": 42.5, "rounds": 3, "tool_calls_count": 4, "reasoning_chars": 1200, "status": "completed"}
                ]
                s_th["round_telemetry"] = [{"round": 1, "prompt_tokens": 500, "cached_tokens": 0}]
                s_th["erc_only_validated_rev"] = 7
                snap_th = app_mod._snapshot_session(s_th)
            app_mod._persist_session_snapshot(sid_th, snap_th)
            reloaded = app_mod._load_session_from_disk(sid_th)
            self.assertIsNotNone(reloaded)
            self.assertEqual(reloaded["turn_history"][0]["elapsed_s"], 42.5)
            self.assertEqual(len(reloaded["round_telemetry"]), 1)
            self.assertEqual(reloaded["erc_only_validated_rev"], 7)
        finally:
            app_mod._delete_session(sid_th)

        html_src = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("renderTurnMetaHtml", html_src)
        self.assertIn("incomplete_unsimulated", html_src)

    def test_top5_auto_effort_batch_wiring_verifier_causality_and_subcircuit(self) -> None:
        import copy
        import app as app_mod
        import logic_verifier

        # --- Top 1: Auto effort scheduler (stage-internal escalation, no punitive budget shrinking) ---
        self.assertEqual(app_mod._select_auto_effort(1, "initial", 0, has_draft=False), ("plan", 4096))
        self.assertEqual(app_mod._select_auto_effort(2, "incomplete_wiring", 0), ("wiring", 3072))
        self.assertEqual(app_mod._select_auto_effort(2, "incomplete_wiring", 0, prev_hit_cap=True, prev_eng_progress=True), ("wiring", 4096))
        self.assertEqual(app_mod._select_auto_effort(3, "single_conflict_candidates", 0), ("wiring", 3584))
        self.assertEqual(app_mod._select_auto_effort(4, "sim_fail", 1), ("diagnose", 4096))
        self.assertEqual(app_mod._select_auto_effort(4, "sim_fail", 1, prev_hit_cap=True, prev_eng_progress=True), ("diagnose", 5120))
        self.assertEqual(app_mod._select_auto_effort(5, "sim_fail", 2), ("deep", 6144))
        self.assertEqual(app_mod._select_auto_effort(6, "reset_blocked", 0), ("deep", 6144))
        self.assertEqual(app_mod._select_auto_effort(4, "multi_conflict", 2), ("diagnose", 4096))

        # --- Top 2 + Top 1 Auto-Handoff: connect_bus / fanout / tie_pins + atomic validation + auto_sim ---
        sess = {"id": "top5_t", "lock": threading.Lock(), **app_mod._new_session_fields()}
        # Atomic rejection on width mismatch
        p_bad, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1", "chip": "74HC191", "unit": "A"},
                    {"id": "U2", "chip": "74HC48", "unit": "A"},
                ],
                "connect_bus": [{"from": "U1.Q[0:3]", "to": ["U2.A", "U2.B"]}],
            },
            sess,
        )
        self.assertFalse(p_bad["ok"])
        self.assertIn("位宽不一致", p_bad["error"])
        self.assertIsNone(sess["draft_netlist"])  # atomic rollback!

        # Valid batch wiring of 74HC191 -> 74HC48 + fanout + tie_pins -> hits ERC PASS and auto-simulates!
        p_bus, art_bus, meta_bus = app_mod._execute_tool(
            "patch_netlist",
            {
                "title": "BusAutoSim",
                "add_components": [
                    {"id": "U1", "chip": "74HC191", "unit": "A"},
                    {"id": "U2", "chip": "74HC48", "unit": "A"},
                ],
                "set_inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
                "set_outputs": [
                    {"name": "Q0", "net": "BCD_0"},
                    {"name": "SEG_A", "net": "SEG_A"},
                ],
                "connect_bus": [
                    {"from": "U1.Q[0:3]", "to": ["U2.A", "U2.B", "U2.C", "U2.D"], "net_prefix": "BCD_"},
                ],
                "fanout": [{"source": "CLK", "targets": ["U1.CLK"]}],
                "tie_pins": {
                    "VCC": ["U1.LOAD_N", "U2.LT_N", "U2.BI_RBO_N", "U2.RBI_N"],
                    "GND": ["U1.CTEN_N", "U1.D_U", "U1.D0", "U1.D1", "U1.D2", "U1.D3"],
                },
                "connect": [{"net": "SEG_A", "nodes": ["U2.a"]}],
                "validate": "erc",
            },
            sess,
        )
        self.assertTrue(p_bus["ok"], p_bus)
        self.assertTrue(p_bus.get("auto_simulated"))
        self.assertTrue(p_bus.get("simulated"))
        self.assertEqual(p_bus["patch_changed"].get("bus_wires_expanded"), 4)
        self.assertTrue(art_bus and art_bus.get("sim") and art_bus["sim"]["ok"])
        self.assertEqual(sess["validated_rev"], p_bus["netlist_rev"])
        self.assertTrue(meta_bus.get("auto_simulated"))

        # --- Top 3: Canonical FP order invariance + repair candidates + stage-frozen fold ---
        nl_a = copy.deepcopy(sess["draft_netlist"])
        nl_b = copy.deepcopy(sess["draft_netlist"])
        nl_b["nets"] = list(reversed(nl_b["nets"]))
        self.assertEqual(app_mod._canonical_netlist_fp(nl_a), app_mod._canonical_netlist_fp(nl_b))

        # P0 blocks introducing PIN_MULTIPLE_NETS via connect; verify repair_candidates still work on legacy broken drafts
        p_conf, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"connect": [{"net": "ERR_NET", "nodes": ["U2.A"]}], "validate": "erc"},
            sess,
        )
        self.assertFalse(p_conf["ok"])
        self.assertIn("PIN_ALREADY_OWNED", p_conf["error"])
        legacy_broken = copy.deepcopy(sess["draft_netlist"])
        legacy_broken["nets"].append({"name": "ERR_NET", "nodes": ["U2.A"]})
        legacy_erc = simulator.check_erc(legacy_broken)
        legacy_confs, _ = app_mod._extract_structured_conflicts(legacy_broken, legacy_erc.get("errors") or [], base_erc=legacy_erc)
        cands = legacy_confs[0].get("repair_candidates") or []
        self.assertEqual(len(cands), 2)
        self.assertTrue(any(c["disconnect"]["net"] == "ERR_NET" and c["eliminates_conflict"] for c in cands))

        # --- Top 4: verify_logic (equiv, truth_table, simplify, fsm_check) + independent SPEC assertions ---
        eq_ok, _, _ = app_mod._execute_tool(
            "verify_logic",
            {"mode": "equiv", "inputs": ["A", "B"], "expected": "~(A & B)", "candidate": "~A | ~B"},
            sess,
        )
        self.assertTrue(eq_ok["equivalent"])
        eq_bad, _, _ = app_mod._execute_tool(
            "verify_logic",
            {"mode": "equiv", "inputs": ["A", "B"], "expected": "A ^ B", "candidate": "A | B"},
            sess,
        )
        self.assertFalse(eq_bad["equivalent"])
        self.assertEqual(eq_bad["counterexample"]["inputs"], {"A": 1, "B": 1})

        simp, _, _ = app_mod._execute_tool(
            "verify_logic",
            {"mode": "simplify", "inputs": ["A", "B", "C"], "minterms": [1, 3, 5, 7]},
            sess,
        )
        self.assertEqual(simp["sop"], "C")

        fsm, _, _ = app_mod._execute_tool(
            "verify_logic",
            {
                "mode": "fsm_check",
                "initial_state": "01",
                "transitions": {"00": "01", "01": "10", "10": "11", "11": "01"},
            },
            sess,
        )
        self.assertEqual(fsm["period"], 3)
        self.assertTrue(fsm["is_self_starting"])

        # Independent SPEC_PASS vs SPEC_FAIL gating on Full Adder
        sess_fa = {"id": "spec_fa", "lock": threading.Lock(), **app_mod._new_session_fields()}
        fa_nl = build_full_adder_netlist()
        s_pass, _, m_pass = app_mod._execute_tool(
            "simulate_netlist",
            {
                "netlist": fa_nl,
                "mode": "comb",
                "assertions": [
                    {"type": "truth_table_expr", "output": "S", "expr": "A ^ B ^ Ci"},
                    {"type": "truth_table_expr", "output": "Co", "expr": "(A & B) | (Ci & (A ^ B))"},
                ],
            },
            sess_fa,
        )
        self.assertTrue(s_pass["ok"], s_pass)
        self.assertEqual(s_pass["validation_status"], "SPEC_PASS")
        self.assertEqual(m_pass["spec_status"], "SPEC_PASS")
        self.assertEqual(sess_fa["validated_rev"], s_pass["netlist_rev"])

        # Wrong assertion -> SPEC_FAIL must NOT promote validated_rev!
        s_fail, _, m_fail = app_mod._execute_tool(
            "simulate_netlist",
            {
                "netlist": fa_nl,
                "mode": "comb",
                "assertions": [{"type": "truth_table_expr", "output": "S", "expr": "A & B & Ci"}],
            },
            sess_fa,
        )
        self.assertFalse(s_fail["ok"])
        self.assertEqual(s_fail["validation_status"], "SPEC_FAIL")
        self.assertEqual(m_fail["spec_status"], "SPEC_FAIL")
        self.assertEqual(sess_fa["validated_rev"], -1)
        self.assertIsNotNone(s_fail["spec_check"]["first_failure"])

        # --- Top 5: Pin-level causal diagnostics + side-effect-free isolated subcircuit testbench ---
        # Stuck 74HC191 (CTEN_N tied to VCC via U_INV or direct VCC) -> causal_findings traces U1.CTEN_N <- VCC
        stuck_191 = {
            "title": "Stuck191",
            "components": [
                {"id": "U1", "chip": "74HC191", "unit": "A"},
                {"id": "U_UNWIRED", "chip": "74HC48", "unit": "A"},  # unwired stage 2!
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": "Q0", "net": "Q0"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.LOAD_N", "U1.CTEN_N"]},  # CTEN_N=1 blocks counting!
                {"name": "GND", "nodes": ["GND", "U1.D_U", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "Q0", "nodes": ["U1.Q0"]},
            ],
        }
        sess_sub = {"id": "sub_t", "lock": threading.Lock(), **app_mod._new_session_fields()}
        sess_sub["draft_netlist"] = copy.deepcopy(stuck_191)
        sess_sub["netlist_rev"] = 5
        # Isolated testbench on scope=["U1"] succeeds despite U_UNWIRED floating pins, AND reports causal_findings!
        sub_res, _, _ = app_mod._execute_tool(
            "simulate_subcircuit",
            {"scope": ["U1"], "mode": "seq", "cycles": 6, "reset_cycles": 0},
            sess_sub,
        )
        self.assertTrue(sub_res["ok"], sub_res)
        self.assertTrue(sub_res["isolated_scope"])
        self.assertEqual(sess_sub["netlist_rev"], 5)  # main draft untouched!
        ev_diag = sub_res.get("event_diagnostics") or {}
        self.assertEqual(ev_diag["registers"]["U1"]["clock_edges"], 6)
        self.assertEqual(ev_diag["registers"]["U1"]["enabled_edges"], 0)
        self.assertTrue(ev_diag.get("causal_findings"))
        self.assertIn("U1.CTEN_N", ev_diag["causal_findings"][0]["driver_trace"])

        # Missing boundary input -> refuses silently tying to 0 and returns UNSAFE_BOUNDARY
        ext_nl = {
            "title": "ExtBoundary",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "U2A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [{"name": "IN", "kind": "signal"}],
            "outputs": [{"name": "OUT", "net": "OUT"}],
            "nets": [
                {"name": "IN", "nodes": ["IN", "U1A.A"]},
                {"name": "MID", "nodes": ["U1A.Y", "U2A.A"]},
                {"name": "OUT", "nodes": ["U2A.Y"]},
            ],
        }
        ub = simulator.simulate_subcircuit(ext_nl, scope=["U2A"])
        self.assertFalse(ub["ok"])
        self.assertEqual(ub["code"], "UNSAFE_BOUNDARY")
        self.assertIn("MID", ub["missing_boundary_inputs"])
        # Supplying boundary_inputs={"MID": 1} -> clean isolated simulation succeeds!
        ub_ok = simulator.simulate_subcircuit(ext_nl, scope=["U2A"], boundary_inputs={"MID": 1}, mode="comb")
        self.assertTrue(ub_ok["ok"], ub_ok)
        self.assertEqual(ub_ok["truth_table"][0]["outputs"]["OUT"], 0)

        # Frontend includes Auto effort toggle + persistence
        html_src = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-effort="auto"', html_src)
        self.assertIn("dla_effort", html_src)
        self.assertIn("SPEC PASS", html_src)
        self.assertIn("AUTO SIM", html_src)

    def test_astra_top5_cross_review_regressions(self):
        """Permanent regression suite covering all Astra P0/P1/P2 cross-review counterexamples."""
        import copy
        import threading
        import app as app_mod
        import logic_verifier as lv

        # ---- P0-01: SPEC_FAIL must NEVER be bypassed via render_schematic(netlist=N) or dropping assertions ----
        inv_nl = {
            "title": "InvSpecFailGate",
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "inputs": [{"name": "A", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                {"name": "Y", "nodes": ["U1A.Y"]},
            ],
        }
        sess = {"id": "p0_gate", "lock": threading.Lock(), **app_mod._new_session_fields()}
        s_fail, _, _ = app_mod._execute_tool(
            "simulate_netlist",
            {"netlist": inv_nl, "mode": "comb", "assertions": [{"type": "truth_table_expr", "output": "Y", "expr": "A"}]},
            sess,
        )
        self.assertFalse(s_fail["ok"])
        self.assertEqual(s_fail["validation_status"], "SPEC_FAIL")
        self.assertEqual(sess["validated_rev"], -1)
        # Attempt bypass 1: render_schematic WITH explicit identical netlist -> MUST BE BLOCKED!
        r_bypass, _, _ = app_mod._execute_tool("render_schematic", {"netlist": inv_nl}, sess)
        self.assertFalse(r_bypass["ok"])
        self.assertEqual(r_bypass.get("code"), "SPEC_VALIDATION_FAILED")
        self.assertEqual(sess["validated_rev"], -1)
        # Attempt bypass 2: simulate_netlist WITHOUT assertions on exact same failing netlist -> MUST BE BLOCKED!
        s_drop, _, _ = app_mod._execute_tool("simulate_netlist", {"netlist": inv_nl, "mode": "comb"}, sess)
        self.assertFalse(s_drop["ok"])
        self.assertEqual(s_drop.get("code"), "SPEC_VALIDATION_FAILED")
        self.assertEqual(sess["validated_rev"], -1)
        # Fixing the circuit (double inverter so Y == A) satisfies the original assertion and allows render_schematic!
        fixed_buf_nl = {
            "title": "InvSpecFailGate",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "U1B", "chip": "74HC04", "unit": "B"},
            ],
            "inputs": [{"name": "A", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                {"name": "MID", "nodes": ["U1A.Y", "U1B.A"]},
                {"name": "Y", "nodes": ["U1B.Y"]},
            ],
        }
        s_pass, _, _ = app_mod._execute_tool(
            "simulate_netlist",
            {"netlist": fixed_buf_nl, "mode": "comb", "assertions": [{"type": "truth_table_expr", "output": "Y", "expr": "A"}]},
            sess,
        )
        self.assertTrue(s_pass["ok"], s_pass)
        self.assertEqual(s_pass["validation_status"], "SPEC_PASS")
        r_ok, _, _ = app_mod._execute_tool("render_schematic", {}, sess)
        self.assertTrue(r_ok["ok"], r_ok)

        # ---- P0-02 + P1-07 + P2-03: No empty-assertion vacuous SPEC_PASS, no truncated-table false pass, CI matching ----
        comb_sim = simulator.simulate_netlist(inv_nl, mode="comb")
        # Empty truth_table_rows / empty expected / empty output_sequence / empty state_sequence must FAIL!
        for bad_assert in (
            {"type": "truth_table_rows", "rows": []},
            {"type": "truth_table_rows", "rows": [{}]},
            {"type": "truth_table_rows", "rows": [{"inputs": {"A": 0}, "outputs": {}}]},
            {"type": "output_sequence", "output": "Y", "expected": ""},
            {"type": "state_sequence", "expected": []},
            {"type": "reset_state", "expected": {}},
            {"type": "reg_range", "reg": "U1"},
            {"type": "period"},
        ):
            sc_bad = lv.evaluate_spec_assertions(comb_sim, [bad_assert])
            self.assertEqual(sc_bad["status"], "SPEC_FAIL", f"Expected SPEC_FAIL for {bad_assert}, got {sc_bad}")

        # Case-insensitive keys in truth_table_rows & partial-input ALL-row checking
        sc_ci = lv.evaluate_spec_assertions(
            comb_sim,
            [{"type": "truth_table_rows", "rows": [{"inputs": {"a": 0}, "outputs": {"y": 1}}, {"inputs": {"a": 1}, "outputs": {"y": 0}}]}],
        )
        self.assertEqual(sc_ci["status"], "SPEC_PASS", sc_ci)
        # Partial input ({}) matches both rows (A=0->Y=1 and A=1->Y=0); asserting y=1 must FAIL (not pass on row 0!)
        sc_partial = lv.evaluate_spec_assertions(
            comb_sim,
            [{"type": "truth_table_rows", "rows": [{"inputs": {}, "outputs": {"y": 1}}]}],
        )
        self.assertEqual(sc_partial["status"], "SPEC_FAIL", sc_partial)

        # Truncated 7-input truth table (64 of 128 rows) must NOT return SPEC_PASS unless allow_partial=True!
        seven_in_sim = {
            "mode": "combinational",
            "inputs": ["A", "B", "C", "D", "E", "F", "G"],
            "outputs": ["Y"],
            "truth_table": [
                {"inputs": dict(zip("ABCDEFG", [(i >> b) & 1 for b in range(7)])), "outputs": {"Y": i & 1}}
                for i in range(64)
            ],
        }
        sc_trunc = lv.evaluate_spec_assertions(
            seven_in_sim,
            [{"type": "truth_table_expr", "output": "Y", "expr": "A"}],
        )
        self.assertEqual(sc_trunc["status"], "INCONCLUSIVE", sc_trunc)
        sc_trunc_allow = lv.evaluate_spec_assertions(
            seven_in_sim,
            [{"type": "truth_table_expr", "output": "Y", "expr": "A", "allow_partial": True}],
        )
        self.assertEqual(sc_trunc_allow["status"], "SPEC_PASS", sc_trunc_allow)

        # reset_state MUST require phase == "reset" (reset_cycles=0 -> INCONCLUSIVE, never SPEC_PASS; initial_state checks run[0])
        seq_no_reset_sim = {
            "mode": "sequential",
            "states": [{"cycle": 0, "phase": "run", "regs": {"U1": "0000"}, "outputs": {"Q0": 0}, "state_bits": "0000"}],
        }
        self.assertEqual(
            lv.evaluate_spec_assertions(seq_no_reset_sim, [{"type": "reset_state", "expected": {"u1": "0000"}}])["status"],
            "INCONCLUSIVE",
        )
        self.assertEqual(
            lv.evaluate_spec_assertions(seq_no_reset_sim, [{"type": "initial_state", "expected": {"u1": "0000"}}])["status"],
            "SPEC_PASS",
        )

        # ---- P1-01 & P1-03: Subcircuit rejects cross-boundary multi-driver & feedback loops; supports mixed vector+sweep ----
        # 1) Cross-boundary feedback loop: U1A -> U2A -> U1A (isolating U1A alone breaks loop!)
        fb_nl = {
            "title": "CrossBoundaryFeedback",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "U2A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [],
            "outputs": [{"name": "N1", "net": "N1"}],
            "nets": [
                {"name": "N1", "nodes": ["U1A.Y", "U2A.A"]},
                {"name": "N2", "nodes": ["U2A.Y", "U1A.A"]},
            ],
        }
        fb_res = simulator.simulate_subcircuit(fb_nl, scope=["U1A"], boundary_inputs={"N2": 0}, mode="comb")
        self.assertFalse(fb_res["ok"])
        self.assertEqual(fb_res.get("code"), "UNSAFE_BOUNDARY")
        self.assertTrue(fb_res.get("cross_boundary_feedback"))
        fb_allow = simulator.simulate_subcircuit(
            fb_nl, scope=["U1A"], boundary_inputs={"N2": 0}, mode="comb", allow_break_feedback=True
        )
        self.assertTrue(fb_allow["ok"], fb_allow)
        self.assertTrue(fb_allow.get("assumption_warning"))

        # 2) Shared multi-driver across boundary: U1A.Y and U2A.Y both drive SHARED_NET
        md_nl = {
            "title": "SharedMultiDriver",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "U2A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [{"name": "IN", "kind": "signal"}],
            "outputs": [{"name": "OUT", "net": "SHARED"}],
            "nets": [
                {"name": "IN", "nodes": ["IN", "U1A.A", "U2A.A"]},
                {"name": "SHARED", "nodes": ["U1A.Y", "U2A.Y"]},
            ],
        }
        md_res = simulator.simulate_subcircuit(md_nl, scope=["U1A"], mode="comb")
        self.assertFalse(md_res["ok"])
        self.assertEqual(md_res.get("code"), "UNSAFE_BOUNDARY")
        self.assertIn("SHARED", md_res.get("shared_multidriver_nets") or [])

        # 3) Mixed vector list + "sweep" Cartesian product: {"A": [0, 1], "B": "sweep"} -> 4 rows!
        and_nl = {
            "title": "AndSubcircuit",
            "components": [{"id": "U1A", "chip": "74HC08", "unit": "A"}],
            "inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                {"name": "B", "nodes": ["B", "U1A.B"]},
                {"name": "Y", "nodes": ["U1A.Y"]},
            ],
        }
        mix_res = simulator.simulate_subcircuit(
            and_nl, scope=["U1A"], boundary_inputs={"A": [0, 1], "B": "sweep"}, mode="comb"
        )
        self.assertTrue(mix_res["ok"], mix_res)
        self.assertEqual(len(mix_res["truth_table"]), 4)
        self.assertEqual([r["outputs"]["Y"] for r in mix_res["truth_table"]], [0, 0, 0, 1])

        # ---- P1-02: Async event counting must NOT inflate per settle() iteration ----
        load_stuck_191 = {
            "title": "LoadHeldLow",
            "components": [{"id": "U1", "chip": "74HC191", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": "Q0", "net": "Q0"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "GND", "nodes": ["GND", "U1.LOAD_N", "U1.CTEN_N", "U1.D_U", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "Q0", "nodes": ["U1.Q0"]},
            ],
        }
        sim_l = simulator.simulate_netlist(load_stuck_191, mode="seq", cycles=6, reset_cycles=0)
        self.assertTrue(sim_l["ok"], sim_l)
        u1_ev = sim_l["event_diagnostics"]["registers"]["U1"]
        # Held continuously low for 6 cycles: 1 assertion edge, NOT 36 settle iterations!
        self.assertEqual(u1_ev["load_events"], 1)
        self.assertEqual(u1_ev["async_assertions"].get("LOAD_N=0"), 1)
        self.assertEqual(u1_ev["async_active_phases"].get("LOAD_N=0"), 12)  # 6 high + 6 low settled phases

        # ---- P1-04 + P1-08 + P2-01 + P2-02: Exact QM cover, strict validation, infix ops before '(', depth cap ----
        # Classic cyclic Petrick counterexample: greedy gives 4 terms, exact QM gives 3!
        qm_opt = lv.simplify_boolean(inputs=["A", "B", "C", "D"], minterms=[0, 1, 2, 5, 6, 7, 8, 10])
        self.assertEqual(qm_opt["term_count"], 3, qm_opt)
        # Verify simplified SOP is 100% equivalent to minterm spec
        tt_check = lv.build_truth_table({"Y": qm_opt["sop"]}, inputs=["A", "B", "C", "D"])
        self.assertEqual(tt_check["minterms"]["Y"], [0, 1, 2, 5, 6, 7, 8, 10])

        # P2-01: Infix keyword before '(' parses cleanly as operator, not function call
        eq_kw = lv.check_boolean_equiv("A AND (B | C)", "(A & B) OR (A & C)", inputs=["A", "B", "C"])
        self.assertTrue(eq_kw["equivalent"], eq_kw)
        eq_xor = lv.check_boolean_equiv("A XOR (B & C)", "A ^ (B & C)", inputs=["A", "B", "C"])
        self.assertTrue(eq_xor["equivalent"], eq_xor)

        # P2-02: Deep nested parens raise ExprError, never RecursionError
        with self.assertRaises(lv.ExprError):
            lv.build_truth_table({"Y": "(" * 120 + "A" + ")" * 120}, inputs=["A"])

        # P1-08: Duplicate vars and out-of-range minterms raise ExprError
        with self.assertRaises(lv.ExprError):
            lv.build_truth_table({"Y": "A"}, inputs=["A", "A"])
        with self.assertRaises(lv.ExprError):
            lv.simplify_boolean(inputs=["A", "B"], minterms=[0, 99])
        with self.assertRaises(lv.ExprError):
            lv.simplify_boolean(inputs=["A", "B"], minterms=None, expr=None)

        # ---- P1-06: Batch wiring electrical atomicity (reject pin conflicts, net_prefix collisions, unknown ports) ----
        sess_bw = {"id": "p1_bw", "lock": threading.Lock(), **app_mod._new_session_fields()}
        p_init, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {
                "title": "BatchAtomicity",
                "add_components": [
                    {"id": "U1A", "chip": "74HC04", "unit": "A"},
                    {"id": "U1B", "chip": "74HC04", "unit": "B"},
                ],
                "set_inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
                "connect": [
                    {"net": "N_CLK", "nodes": ["CLK", "U1A.A"]},
                    {"net": "BUS_0", "nodes": ["U1A.Y"]},
                ],
            },
            sess_bw,
        )
        self.assertTrue(p_init["ok"])
        rev_before = sess_bw["netlist_rev"]
        # 1) Unknown port typo in fanout -> rejected atomically!
        p_typo, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"fanout": [{"source": "CLK_TYPO", "targets": ["U1B.A"]}]},
            sess_bw,
        )
        self.assertFalse(p_typo["ok"])
        self.assertEqual(sess_bw["netlist_rev"], rev_before)
        # 2) Pre-wired pin U1A.A attached to different net via tie_pins -> rejected atomically!
        p_conf, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"tie_pins": {"GND": ["U1A.A"]}},
            sess_bw,
        )
        self.assertFalse(p_conf["ok"])
        self.assertIn("批量接线冲突", p_conf["error"])
        self.assertEqual(sess_bw["netlist_rev"], rev_before)
        # 3) connect_bus net_prefix colliding with unrelated existing net BUS_0 -> rejected atomically!
        p_pref, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"connect_bus": [{"from": ["U1B.Y"], "to": ["U1B.A"], "net_prefix": "BUS_"}]},
            sess_bw,
        )
        self.assertFalse(p_pref["ok"])
        self.assertIn("总线网名冲突", p_pref["error"])
        # 4) fanout on external input CLK reuses existing N_CLK net cleanly!
        p_fo, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"fanout": [{"source": "CLK", "targets": ["U1B.A"]}], "auto_sim": False},
            sess_bw,
        )
        self.assertTrue(p_fo["ok"], p_fo)
        clk_nets = [n for n in sess_bw["draft_netlist"]["nets"] if "CLK" in n["nodes"]]
        self.assertEqual(len(clk_nets), 1)
        self.assertEqual(clk_nets[0]["name"], "N_CLK")
        self.assertIn("U1B.A", clk_nets[0]["nodes"])

        # ---- P2-05: _canonical_netlist_fp distinguishes swapped output nets; _extract_failure_signature preserves 0 ----
        nl_swap_a = {
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}, {"id": "U1B", "chip": "74HC04", "unit": "B"}],
            "inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
            "outputs": [{"name": "Y1", "net": "N1"}, {"name": "Y2", "net": "N2"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                {"name": "B", "nodes": ["B", "U1B.A"]},
                {"name": "N1", "nodes": ["U1A.Y"]},
                {"name": "N2", "nodes": ["U1B.Y"]},
            ],
        }
        nl_swap_b = copy.deepcopy(nl_swap_a)
        nl_swap_b["nets"][2]["name"] = "N2"
        nl_swap_b["nets"][3]["name"] = "N1"
        self.assertNotEqual(app_mod._canonical_netlist_fp(nl_swap_a), app_mod._canonical_netlist_fp(nl_swap_b))

        sig_zero = app_mod._extract_failure_signature(
            "simulate_netlist",
            {"ok": False, "spec_check": {"status": "SPEC_FAIL", "first_failure": {"id": 1, "type": "period", "actual": 0}}},
            "fp1",
        )
        sig_none = app_mod._extract_failure_signature(
            "simulate_netlist",
            {"ok": False, "spec_check": {"status": "SPEC_FAIL", "first_failure": {"id": 1, "type": "period", "actual": None}}},
            "fp1",
        )
        self.assertNotEqual(sig_zero, sig_none)
        self.assertTrue(sig_zero.endswith(":0"), sig_zero)

        # ---- Pin-typo deadlock immunity (U1.LOADE -> rejected atomically with U1.LOAD_N & U1.11 escape) ----
        sess_pin = {"id": "pin_typo_t", "lock": threading.Lock(), **app_mod._new_session_fields()}
        p_add191, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"add_components": [{"id": "U1", "chip": "74HC191", "unit": "A"}], "validate": "erc"},
            sess_pin,
        )
        self.assertTrue(p_add191["ok"])
        rev_clean = sess_pin["netlist_rev"]
        p_bad_pin, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"connect": [{"net": "VCC", "nodes": ["U1.LOADE"]}], "validate": "erc"},
            sess_pin,
        )
        self.assertFalse(p_bad_pin["ok"])
        self.assertFalse(p_bad_pin["applied"])
        self.assertEqual(p_bad_pin.get("code"), "INVALID_PIN")
        self.assertIn("U1.LOAD_N", p_bad_pin["error"])
        self.assertIn("U1.11", p_bad_pin["error"])
        self.assertEqual(sess_pin["netlist_rev"], rev_clean)  # draft NOT polluted!

        # Physical pin escape hatch U1.11 normalizes cleanly to U1.LOAD_N!
        p_num_pin, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"connect": [{"net": "VCC", "nodes": ["U1.11"]}], "validate": "erc"},
            sess_pin,
        )
        self.assertTrue(p_num_pin["ok"], p_num_pin)
        vcc_net = next(n for n in sess_pin["draft_netlist"]["nets"] if n["name"] == "VCC")
        self.assertIn("U1.LOAD_N", vcc_net["nodes"])

        # Self-canceling disconnect + connect on same (net, node) is rejected!
        p_noop, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"disconnect": [{"net": "VCC", "nodes": ["U1.LOAD_N"]}], "connect": [{"net": "VCC", "nodes": ["U1.LOAD_N"]}]},
            sess_pin,
        )
        self.assertFalse(p_noop["ok"])
        self.assertIn("自抵消", p_noop["error"])

        # _extract_failure_signature catches patch_netlist draft_status=='conflict' independent of unrelated net edits (P1-07)
        sig_conf = app_mod._extract_failure_signature(
            "patch_netlist",
            {"ok": True, "draft_status": "conflict", "erc": {"conflicts": [{"code": "PIN_MULTIPLE_NETS", "pin": "U1.Q0"}]}},
            "fp_c",
        )
        self.assertEqual(sig_conf, "erc:PIN_MULTIPLE_NETS:U1.Q0")

        # Frontend regression checks: clearWorkspaceView clears overrides, Auto hint present, zero <details> in chat folds
        html_src = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("推荐 Auto", html_src)
        self.assertNotIn('createElement("details")', html_src)
        self.assertIn("function clearWorkspaceView() {\n    state.sessionInventoryOverrides = {};", html_src)

    def test_astra_full_readiness_p0_p1_regressions(self) -> None:
        """Permanent regression suite for Astra full-system production readiness P0/P1 findings."""
        import copy
        import threading
        import app as app_mod
        import logic_verifier as lv

        # P0-02: 74HC191 async LOAD_N = ~(Q3 & Q1) mod-10 counter MUST converge with known bits (ZERO 'X'!)
        mod10 = {
            "title": "Mod10Async",
            "components": [{"id": "U1", "chip": "74HC191", "unit": "A"}, {"id": "G1A", "chip": "74HC00", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": "Q0", "net": "Q0"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "GND", "nodes": ["GND", "U1.CTEN_N", "U1.D_U", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "Q0", "nodes": ["U1.Q0"]},
                {"name": "Q1", "nodes": ["U1.Q1", "G1A.A"]},
                {"name": "Q3", "nodes": ["U1.Q3", "G1A.B"]},
                {"name": "LD_N", "nodes": ["G1A.Y", "U1.LOAD_N"]},
            ],
        }
        sm10 = simulator.simulate_netlist(mod10, mode="seq", cycles=14, reset_cycles=0)
        self.assertTrue(sm10["ok"], sm10)
        self.assertEqual(sm10["cycle_info"]["period"], 10)
        vals10 = [int(st["regs"]["U1"], 2) for st in sm10["states"] if st["phase"] == "run"]
        self.assertEqual(vals10[:12], [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 0, 1])

        # P0-03: Both sync (RCO_N->CTEN_N) and ripple (RCO_N->CLK) 74HC191 cascades count identically!
        for mode_nm, conn_carry, u2_clk, u2_cten in [
            ("sync_RCO_CTEN", ("U1.RCO_N", "U2.CTEN_N"), "U2.CLK", None),
            ("ripple_RCO_CLK", ("U1.RCO_N", "U2.CLK"), None, "U2.CTEN_N"),
        ]:
            cnets = [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"] + ([u2_clk] if u2_clk else [])},
                {"name": "VCC", "nodes": ["VCC", "U1.LOAD_N", "U2.LOAD_N"]},
                {"name": "GND", "nodes": ["GND", "U1.CTEN_N", "U1.D_U", "U2.D_U", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.D0", "U2.D1", "U2.D2", "U2.D3"] + ([u2_cten] if u2_cten else [])},
                {"name": "CARRY", "nodes": list(conn_carry)},
                {"name": "U2Q0", "nodes": ["U2.Q0"]},
            ]
            sc = simulator.simulate_netlist(
                {
                    "title": mode_nm,
                    "components": [{"id": "U1", "chip": "74HC191", "unit": "A"}, {"id": "U2", "chip": "74HC191", "unit": "A"}],
                    "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
                    "outputs": [{"name": "U2Q0", "net": "U2Q0"}],
                    "nets": cnets,
                },
                mode="seq",
                cycles=34,
                reset_cycles=0,
            )
            self.assertTrue(sc["ok"], sc)
            u2_vals = [int(st["regs"]["U2"], 2) for st in sc["states"] if st["phase"] == "run"]
            self.assertEqual(u2_vals[14:19], [0, 0, 1, 1, 1], f"{mode_nm}: {u2_vals[14:19]}")
            self.assertEqual(max(u2_vals), 2)

        # P0-04: Unknown XXXX state can NEVER produce a valid period or SPEC_PASS!
        self.assertEqual(simulator._find_main_cycle(["XXXX", "XXXX", "XXXX"]), (None, []))
        x_sim = {
            "mode": "sequential",
            "has_unknown_states": True,
            "cycle_info": {"period": 1, "main_cycle": ["XXXX"]},
            "sequences": {"Q0": "XXXX"},
            "state_sequence": ["XXXX", "XXXX"],
            "states": [{"cycle": 0, "phase": "run", "regs": {"U1": "XXXX"}, "outputs": {"Q0": "X"}}],
        }
        self.assertNotEqual(lv.evaluate_spec_assertions(x_sim, [{"type": "period", "expected": 1}])["status"], "SPEC_PASS")
        self.assertNotEqual(lv.evaluate_spec_assertions(x_sim, [{"type": "output_sequence", "output": "Q0", "expected": "0"}])["status"], "SPEC_PASS")

        # P0-05 & P0-06: Title-only rename AND weaker assertion set CANNOT bypass a prior SPEC_FAIL!
        sess = {"id": "p05_06", "lock": threading.Lock(), **app_mod._new_session_fields()}
        s_fail, _, _ = app_mod._execute_tool(
            "simulate_netlist",
            {"netlist": mod10, "mode": "seq", "cycles": 14, "reset_cycles": 0, "assertions": [{"type": "period", "expected": 12}]},
            sess,
        )
        self.assertFalse(s_fail["ok"])
        # Rename title ONLY -> render_schematic MUST still be BLOCKED!
        mod10_renamed = copy.deepcopy(mod10)
        mod10_renamed["title"] = "TotallyDifferentTitle"
        r_ren, _, _ = app_mod._execute_tool("render_schematic", {"netlist": mod10_renamed}, sess)
        self.assertFalse(r_ren["ok"])
        self.assertEqual(r_ren.get("code"), "SPEC_VALIDATION_FAILED")
        # Submit a DIFFERENT weaker assertion (reg_range 0..9 passes, doesn't cover failed period=12) -> MUST still be BLOCKED!
        s_weak, _, _ = app_mod._execute_tool(
            "simulate_netlist",
            {"netlist": mod10, "mode": "seq", "cycles": 14, "reset_cycles": 0, "assertions": [{"type": "reg_range", "reg": "U1", "min": 0, "max": 9}]},
            sess,
        )
        self.assertFalse(s_weak["ok"])
        self.assertEqual(s_weak.get("code"), "SPEC_VALIDATION_FAILED")

        # P0-07: Explicit render_schematic enforces physical inventory limits!
        over_inv_nl = {
            "title": "OverInvRender",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "U2A", "chip": "74HC04", "unit": "A"},
                {"id": "U3A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [{"name": "A", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "N3"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                {"name": "N1", "nodes": ["U1A.Y", "U2A.A"]},
                {"name": "N2", "nodes": ["U2A.Y", "U3A.A"]},
                {"name": "N3", "nodes": ["U3A.Y"]},
            ],
        }
        sess_inv = {"id": "p07_inv", "lock": threading.Lock(), **app_mod._new_session_fields()}
        r_over, _, _ = app_mod._execute_tool("render_schematic", {"netlist": over_inv_nl}, sess_inv)
        self.assertFalse(r_over["ok"])
        self.assertEqual(r_over.get("code"), "INVENTORY_EXCEEDED")

        # P0-08: Disconnected SEG7_CC is rejected by ERC!
        disc_seg = {
            "title": "DiscSeg",
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}, {"id": "S1", "chip": "SEG7_CC", "unit": "A"}],
            "inputs": [{"name": "A", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [{"name": "A", "nodes": ["A", "U1A.A"]}, {"name": "Y", "nodes": ["U1A.Y"]}],
        }
        erc_seg = simulator.check_erc(disc_seg)
        self.assertFalse(erc_seg["ok"])
        self.assertTrue(any("S1.COM" in e for e in erc_seg["errors"]))
        self.assertTrue(any("a~g" in e for e in erc_seg["errors"]))

        # P1-01 & P1-02: Numeric pin connect U1.11 + numeric pin disconnect U1.11 works; 74HC48 A vs a distinct in FP!
        sess_pin = {"id": "p101", "lock": threading.Lock(), **app_mod._new_session_fields()}
        app_mod._execute_tool("patch_netlist", {"add_components": [{"id": "U1", "chip": "74HC191", "unit": "A"}], "validate": "erc"}, sess_pin)
        pc, _, _ = app_mod._execute_tool("patch_netlist", {"connect": [{"net": "VCC", "nodes": ["U1.11"]}], "validate": "erc"}, sess_pin)
        self.assertTrue(pc["ok"])
        pd, _, _ = app_mod._execute_tool("patch_netlist", {"disconnect": [{"net": "VCC", "nodes": ["U1.11"]}], "validate": "erc"}, sess_pin)
        self.assertTrue(pd["ok"])
        self.assertTrue(pd["changed"])
        self.assertFalse(pd["patch_changed"].get("unmatched_disconnects"))
        vcc_after = [n for n in sess_pin["draft_netlist"]["nets"] if n["name"] == "VCC"]
        self.assertTrue(not vcc_after or "U1.LOAD_N" not in vcc_after[0]["nodes"])

        nl_48_a = {"components": [{"id": "U2", "chip": "74HC48", "unit": "A"}], "inputs": [], "outputs": [], "nets": [{"name": "N", "nodes": ["U2.A"]}]}
        nl_48_b = {"components": [{"id": "U2", "chip": "74HC48", "unit": "A"}], "inputs": [], "outputs": [], "nets": [{"name": "N", "nodes": ["U2.a"]}]}
        self.assertNotEqual(app_mod._canonical_netlist_fp(nl_48_a), app_mod._canonical_netlist_fp(nl_48_b))

        # P1-06: patch_netlist(validate="sim") forwards assertions!
        sess_vs = {"id": "p106", "lock": threading.Lock(), **app_mod._new_session_fields()}
        p_vs, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {
                "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                "set_inputs": [{"name": "A", "kind": "signal"}],
                "set_outputs": [{"name": "Y", "net": "Y"}],
                "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
                "validate": "sim",
                "mode": "comb",
                "assertions": [{"type": "truth_table_expr", "output": "Y", "expr": "A"}],
            },
            sess_vs,
        )
        self.assertFalse(p_vs["ok"])
        self.assertEqual(p_vs.get("validation_status"), "SPEC_FAIL")

        # P1-18: _trim_messages NEVER produces leading orphan tool messages!
        huge_msgs = [{"role": "user", "content": "原始设计要求：12小时计时器"}]
        for k in range(80):
            huge_msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{k}", "type": "function", "function": {"name": "patch_netlist", "arguments": "{}"}}]})
            huge_msgs.append({"role": "tool", "tool_call_id": f"c{k}", "name": "patch_netlist", "content": "{}"})
        trimmed = app_mod._trim_messages(huge_msgs)
        # Every tool message must be preceded by an assistant with tool_calls (index 2 after pinned user+assistant must NOT be 'tool'!)
        self.assertNotEqual(trimmed[2]["role"], "tool", [m["role"] for m in trimmed[:6]])

        # P1-19: Compaction pins the original user requirement verbatim!
        comp_h, _ = app_mod._compact_history_messages(huge_msgs[:12], {}, keep_tail=2, use_llm=False)
        self.assertIn("原始设计要求：12小时计时器", comp_h[0]["content"])

        # P1-22: Failed render_schematic does NOT overwrite a previously valid rendered draft/artifacts!
        sess_tx = {"id": "p122", "lock": threading.Lock(), **app_mod._new_session_fields()}
        r_good, _, _ = app_mod._execute_tool("render_schematic", {"netlist": mod10}, sess_tx)
        self.assertTrue(r_good["ok"], r_good)
        good_rev = sess_tx["netlist_rev"]
        good_svg = sess_tx["artifacts"]["svg"]
        r_bad, _, _ = app_mod._execute_tool("render_schematic", {"netlist": disc_seg}, sess_tx)
        self.assertFalse(r_bad["ok"])
        self.assertEqual(sess_tx["netlist_rev"], good_rev)
        self.assertEqual(sess_tx["artifacts"]["svg"], good_svg)

    def test_budget_parser_wiring_rename_and_kit_inventory(self) -> None:
        import app as app_mod

        # 1. Constant-LOW Auto effort budgets (honest stage labels, no punitive cap shrinking, no Medium effort)
        self.assertEqual(app_mod._select_auto_effort(1, "initial", 0, has_draft=False), ("plan", 4096))
        self.assertEqual(app_mod._select_auto_effort(2, "lookup_done", 0, has_draft=False), ("plan", 4096))
        self.assertEqual(app_mod._select_auto_effort(3, "logic_checked", 0, has_draft=False), ("plan", 4096))
        self.assertEqual(app_mod._select_auto_effort(3, "logic_fail", 1, has_draft=False), ("diagnose", 4096))
        self.assertEqual(app_mod._select_auto_effort(4, "lookup_done", 0, has_draft=True), ("quick", 2048))
        self.assertEqual(app_mod._select_auto_effort(4, "lookup_done", 0, has_draft=True, prev_hit_cap=True, prev_eng_progress=True), ("quick", 3072))
        self.assertEqual(app_mod._select_auto_effort(5, "validated_ready_to_render", 0, has_draft=True), ("quick", 2048))
        self.assertEqual(app_mod._select_auto_effort(5, "incomplete_wiring", 0, has_draft=True), ("wiring", 3072))
        self.assertEqual(app_mod._select_auto_effort(6, "sim_fail", 1, has_draft=True), ("diagnose", 4096))
        self.assertEqual(app_mod._select_auto_effort(7, "sim_fail", 2, has_draft=True), ("deep", 6144))
        self.assertNotIn("medium", app_mod.REASONING_BUDGET_MAP)
        self.assertEqual(app_mod.REASONING_BUDGET_MAP["low"], 3072)
        self.assertEqual(app_mod.REASONING_BUDGET_MAP["high"], 8192)

        # 1b-archive. Compaction preserves ALL earlier messages in archived_messages / display_messages across multiple compactions!
        cmp_sid = f"cmp_arch_{uuid.uuid4().hex[:8]}"
        try:
            sess_c = app_mod._get_session(cmp_sid)
            with sess_c["lock"]:
                sess_c["messages"] = [
                    {"role": "user", "content": "第一条原始需求：设计12小时计时器"},
                    {"role": "assistant", "content": "收到，先规划第一版方案。"},
                    {"role": "user", "content": "第二条补充：请使用74HC191"},
                    {"role": "assistant", "content": "好的，开始搭建。"},
                    {"role": "user", "content": "第三条补充：检查自启动"},
                    {"role": "assistant", "content": "已完成自启动检查。"},
                ]
                new_h1, info1 = app_mod._compact_history_messages(list(sess_c["messages"]), {}, keep_tail=2, use_llm=False)
                self.assertTrue(info1["compacted"])
                sess_c.setdefault("archived_messages", []).extend(info1.pop("archived_chunk", []))
                sess_c["messages"] = new_h1
                # Append more turns and compact a SECOND time
                sess_c["messages"].extend([
                    {"role": "user", "content": "第四条：继续连数码管"},
                    {"role": "assistant", "content": "数码管连线完成。"},
                    {"role": "user", "content": "第五条：出原理图"},
                    {"role": "assistant", "content": "已出图。"},
                ])
                new_h2, info2 = app_mod._compact_history_messages(list(sess_c["messages"]), {}, keep_tail=2, use_llm=False)
                self.assertTrue(info2["compacted"])
                sess_c.setdefault("archived_messages", []).extend(info2.pop("archived_chunk", []))
                sess_c["messages"] = new_h2
                snap_c = app_mod._snapshot_session(sess_c)
            app_mod._persist_session_snapshot(cmp_sid, snap_c)
            loaded_c = app_mod._load_session_from_disk(cmp_sid)
            self.assertIsNotNone(loaded_c)
            # Active LLM context stays compact (summary + ack + tail = 4 msgs)
            self.assertEqual(len(loaded_c["messages"]), 4)
            # Full user-visible display_messages keeps ALL 5 original user prompts + 2 compaction dividers in chronological order!
            disp_c = app_mod._display_messages_from_session(loaded_c)
            user_texts = [m["content"] for m in disp_c if m.get("role") == "user" and m.get("kind") != "compaction_summary"]
            self.assertEqual(len(user_texts), 5, user_texts)
            self.assertIn("第一条原始需求：设计12小时计时器", user_texts[0])
            self.assertIn("第五条：出原理图", user_texts[-1])
            dividers = [m for m in disp_c if m.get("kind") == "compaction_summary"]
            self.assertEqual(len(dividers), 2)
            # Title & sidebar message_count still reflect full conversation rather than shrinking!
            meta_c = app_mod._meta_from_payload(cmp_sid, loaded_c)
            self.assertEqual(meta_c["message_count"], 10)
            self.assertIn("第一条原始需求", meta_c["title"])
        finally:
            app_mod._delete_session(cmp_sid)

        # 1a. Cross-thread resp.close() AttributeError('peek') during manual Stop cleanly raises RunCancelledError!
        class _ClosingResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                return self

            def __next__(self):
                raise AttributeError("'NoneType' object has no attribute 'peek'")

        cancel_ev = threading.Event()
        cancel_ev.set()
        # Simulate cancel arriving right after initial check (mid-stream close race)
        cancel_mid = threading.Event()
        orig_open = app_mod.NO_PROXY_OPENER.open

        def _fake_open(req, timeout=None):
            cancel_mid.set()
            return _ClosingResp()

        app_mod.NO_PROXY_OPENER.open = _fake_open
        try:
            with self.assertRaises(app_mod.RunCancelledError):
                app_mod._stream_strata_completion(
                    [{"role": "user", "content": "hi"}],
                    "low",
                    lambda _e, _d: None,
                    cancel_event=cancel_mid,
                )
        finally:
            app_mod.NO_PROXY_OPENER.open = orig_open

        # 1b. Attachment validation, multimodal materialization, size/type guards & session cleanup
        att_sid = f"att_{uuid.uuid4().hex[:8]}"
        try:
            # Tiny valid 1x1 PNG
            tiny_png = (
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
            )
            img_meta = app_mod._save_uploaded_attachment(att_sid, "circuit.png", tiny_png)
            self.assertEqual(img_meta["kind"], "image")
            self.assertEqual((img_meta["width"], img_meta["height"]), (1, 1))
            txt_meta = app_mod._save_uploaded_attachment(att_sid, "spec.txt", "计数器要求：0~9".encode("utf-8"))
            self.assertEqual(txt_meta["kind"], "text")

            # Reject bad extension, spoofed PNG header, and oversized text
            with self.assertRaises(ValueError):
                app_mod._save_uploaded_attachment(att_sid, "bad.exe", b"MZ123")
            with self.assertRaises(ValueError):
                app_mod._save_uploaded_attachment(att_sid, "fake.png", b"not-a-png")
            with self.assertRaises(ValueError):
                app_mod._save_uploaded_attachment(att_sid, "big.txt", b"a" * (513 * 1024))

            # Cross-session attachment reference rejected
            with self.assertRaises(ValueError):
                app_mod._resolve_turn_attachments("other_session_id", [img_meta["id"]])

            # Multimodal materialization includes image_url data URI + wrapped text file (reference-only in history!)
            resolved = app_mod._resolve_turn_attachments(att_sid, [img_meta["id"], txt_meta["id"]])
            sanitized = app_mod._sanitize_messages_for_llm(
                [{"role": "user", "content": "看下附件", "attachments": resolved}],
                sid=att_sid,
                include_binary=True,
            )
            self.assertIsInstance(sanitized[0]["content"], list)
            self.assertEqual(sanitized[0]["content"][0]["type"], "text")
            self.assertIn("计数器要求：0~9", sanitized[0]["content"][0]["text"])
            self.assertEqual(sanitized[0]["content"][1]["type"], "image_url")
            self.assertTrue(sanitized[0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,"))

            # Deleting session cleans up its attachment directory
            app_mod._delete_session(att_sid)
            self.assertFalse(app_mod._session_attachments_dir(att_sid).exists())
        finally:
            app_mod._delete_session(att_sid)

        # 2. Empty <tool_call></tool_call> skipped cleanly; unknown/unclosed <tool_call> caught as _invalid_tool_call
        calls_empty, txt_empty = prompts.parse_fallback_tool_calls("准备继续。<tool_call></tool_call><tool_call>  </tool_call>")
        self.assertEqual(calls_empty, [])
        self.assertIn("准备继续", txt_empty)
        calls_unk, _ = prompts.parse_fallback_tool_calls("<tool_call>{}</tool_call>")
        self.assertEqual(len(calls_unk), 1)
        self.assertEqual(calls_unk[0]["name"], "_invalid_tool_call")
        calls_unclosed, txt_unclosed = prompts.parse_fallback_tool_calls('先说明。<tool_call>{"name":"patch_netlist"')
        self.assertEqual(len(calls_unclosed), 1)
        self.assertEqual(calls_unclosed[0]["name"], "_invalid_tool_call")
        self.assertNotIn("patch_netlist", txt_unclosed)

        # 3. build_chip_overview separates 0-qty chips and NEVER recommends a 0-qty chip as substitute!
        ov_text = prompts.build_chip_overview({"74HC08": 0, "74HC10": 0, "74HC00": 0})
        self.assertIn("当前库存为 0", ov_text)
        unavail_line = ov_text.split("当前库存为 0", 1)[1].splitlines()[0]
        self.assertIn("74HC08", unavail_line)
        self.assertIn("74HC00(本次0片)", unavail_line)
        if "改用库内有货的" in unavail_line:
            self.assertNotIn("74HC00", unavail_line.split("改用库内有货的", 1)[1])

        # 4. export_wiring deduplicates multi-unit GND/VCC pins, materializes implicit IC VCC/GND & PULLUP Pin2 VCC!
        multi_u_nl = {
            "title": "MultiUnitDedup",
            "components": [
                {"id": "U1A", "chip": "74HC00", "unit": "A"},
                {"id": "U1B", "chip": "74HC00", "unit": "B"},
                {"id": "U1C", "chip": "74HC00", "unit": "C"},
                {"id": "U2A", "chip": "74HC03", "unit": "A"},
                {"id": "R1", "chip": "PULLUP", "unit": "A"},
            ],
            "inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}, {"name": "OD", "net": "OD"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A", "U1B.A", "U2A.A"]},
                {"name": "B", "nodes": ["B", "U1A.B", "U1B.B", "U2A.B"]},
                {"name": "N1", "nodes": ["U1A.Y", "U1C.A"]},
                {"name": "N2", "nodes": ["U1B.Y", "U1C.B"]},
                {"name": "Y", "nodes": ["U1C.Y"]},
                {"name": "OD", "nodes": ["U2A.Y", "R1.OUT"]},
                {"name": "GND", "nodes": ["GND", "U1A.GND", "U1B.GND", "U1C.GND"]},
            ],
        }
        w = simulator.export_wiring(multi_u_nl)
        self.assertTrue(w["ok"], w)
        gnd_entries = [pc for pc in w["pin_connections"] if pc["net"] == "GND"]
        self.assertEqual(len(gnd_entries), 1)
        u1_gnd_pins = [c for c in gnd_entries[0]["connections"] if c.get("designator") == "U1" and c.get("pin") == 7]
        self.assertEqual(len(u1_gnd_pins), 1, f"Duplicate physical GND pin found: {u1_gnd_pins}")
        vcc_entries = [pc for pc in w["pin_connections"] if pc["net"] == "VCC"]
        self.assertEqual(len(vcc_entries), 1)
        vcc_des = {(c.get("designator"), c.get("pin")) for c in vcc_entries[0]["connections"]}
        self.assertIn(("U1", 14), vcc_des)
        self.assertIn(("U2", 14), vcc_des)
        self.assertIn(("R1", 2), vcc_des)
        r1_pinout = next(ic for ic in w["ic_pinouts"] if ic["designator"] == "R1")
        self.assertEqual([p["pin"] for p in r1_pinout["pins"]], [1, 2])
        self.assertEqual(r1_pinout["pins"][1]["net"], "VCC")
        u1_pinout = next(ic for ic in w["ic_pinouts"] if ic["designator"] == "U1")
        pin_nums = [p["pin"] for p in u1_pinout["pins"]]
        self.assertEqual(pin_nums, sorted(pin_nums))

        # 5. Session rename rejects nonexistent IDs, persists custom title, and rejects stale out-of-order snapshots!
        with self.assertRaises(KeyError):
            app_mod._rename_session(f"missing_{uuid.uuid4().hex[:8]}", "ghost")
        sid = f"rename_{uuid.uuid4().hex[:8]}"
        try:
            sess = app_mod._get_session(sid)
            with sess["lock"]:
                sess["messages"].append({"role": "user", "content": "测试重命名对话"})
                snap1 = app_mod._snapshot_session(sess)
            app_mod._persist_session_snapshot(sid, snap1)
            meta = app_mod._rename_session(sid, "我的12小时时钟实验")
            self.assertEqual(meta["title"], "我的12小时时钟实验")
            with sess["lock"]:
                sess["messages"].append({"role": "assistant", "content": "已完成设计"})
                snap_new = app_mod._snapshot_session(sess)
            # Simulate delayed stale snapshot arriving AFTER newer snapshot!
            app_mod._persist_session_snapshot(sid, snap_new)
            app_mod._persist_session_snapshot(sid, snap1)
            loaded = app_mod._load_session_from_disk(sid)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["title"], "我的12小时时钟实验")
            self.assertTrue(loaded["title_custom"])
            self.assertEqual(len(loaded["messages"]), 2)
        finally:
            app_mod._delete_session(sid)

    def test_erc_classification_fanout_fsm_lifecycle_and_resumable_runs(self) -> None:
        import app as app_mod
        import logic_verifier
        import simulator

        # 1. Unwired SEG7_CC COM & segments -> incomplete (NOT conflict!); wrong COM polarity -> conflict!
        sess = {"id": f"erc_cls_{uuid.uuid4().hex[:6]}", "lock": threading.Lock(), **app_mod._new_session_fields()}
        p1, _, m1 = app_mod._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1", "chip": "74HC191", "unit": "A"},
                    {"id": "D1", "chip": "SEG7_CC", "unit": "A"},
                ],
            },
            sess,
        )
        self.assertTrue(p1["ok"], p1)
        self.assertEqual(p1["draft_status"], "incomplete")
        self.assertEqual(p1["erc"]["conflict_count"], 0)
        self.assertGreater(p1["erc"]["incomplete_count"], 0)
        self.assertEqual(m1["draft_status"], "incomplete")

        # 2. P0 atomically rejects wrong COM rail polarity (D1.COM -> VCC); clean ties still emit all 3 static semantic warnings
        p2_bad, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {
                "tie_pins": {"VCC": ["U1.CTEN_N", "D1.COM"], "GND": ["U1.CLK", "U1.LOAD_N"]},
            },
            sess,
        )
        self.assertFalse(p2_bad["ok"], p2_bad)
        self.assertEqual(p2_bad["code"], "ELECTRICAL_CONFLICT_REJECTED")
        self.assertEqual(len(p2_bad.get("conflicts") or []), 1)

        p2, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {
                "tie_pins": {"VCC": ["U1.CTEN_N"], "GND": ["U1.CLK", "U1.LOAD_N", "D1.COM"]},
            },
            sess,
        )
        self.assertTrue(p2["ok"], p2)
        self.assertEqual(p2["erc"]["conflict_count"], 0)
        sem_w = p2["erc"].get("semantic_warnings") or []
        self.assertTrue(any("CTEN_N" in w for w in sem_w), sem_w)
        self.assertTrue(any("LOAD_N" in w for w in sem_w), sem_w)
        self.assertTrue(any("CLK" in w for w in sem_w), sem_w)

        # 3. connect_bus automatically reuses source pin's existing net (single-net fanout without buffers!)
        sess_fan = {"id": f"fan_{uuid.uuid4().hex[:6]}", "lock": threading.Lock(), **app_mod._new_session_fields()}
        app_mod._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1", "chip": "74HC191", "unit": "A"},
                    {"id": "G1", "chip": "74HC00", "unit": "A"},
                    {"id": "U5", "chip": "74HC48", "unit": "A"},
                    {"id": "D2", "chip": "SEG7_CC", "unit": "A"},
                ],
                "connect": [{"net": "MIN_Q1", "nodes": ["U1.Q1", "G1.B"]}],
            },
            sess_fan,
        )
        p_bus, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {
                "connect_bus": [{"from": "U1.Q[0:3]", "to": ["U5.A", "U5.B", "U5.C", "U5.D"], "net_prefix": "MINU_"}],
            },
            sess_fan,
        )
        self.assertTrue(p_bus["ok"], p_bus)
        net_by_name = {n["name"]: n["nodes"] for n in sess_fan["draft_netlist"]["nets"]}
        self.assertIn("MIN_Q1", net_by_name)
        self.assertIn("U1.Q1", net_by_name["MIN_Q1"])
        self.assertIn("G1.B", net_by_name["MIN_Q1"])
        self.assertIn("U5.B", net_by_name["MIN_Q1"])
        self.assertNotIn("MINU_1", net_by_name)
        self.assertIn("U1.Q1->MIN_Q1", p_bus["patch_changed"].get("reused_source_nets") or [])

        # 4. Multi-output single-net bus-misuse guard rejects shorting U5.a..U5.g into one net!
        p_short, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {
                "connect": [{"net": "SEG_ALL", "nodes": ["U5.a", "U5.b", "U5.c", "D2.a", "D2.b", "D2.c"]}],
            },
            sess_fan,
        )
        self.assertFalse(p_short["ok"])
        self.assertIn("connect_bus", p_short["error"])

        # 5. FSM physical domain check: 0..11 of 4-bit counter -> UNPROVEN (missing 12..15)
        fsm_partial = logic_verifier.check_fsm_transitions(
            {str(i): str((i + 1) % 12) for i in range(12)},
            initial_state="0",
        )
        self.assertEqual(fsm_partial["period"], 12)
        self.assertEqual(fsm_partial["physical_states"], 16)
        self.assertEqual(fsm_partial["missing_states"], ["12", "13", "14", "15"])
        self.assertEqual(fsm_partial["physical_self_starting"], "UNPROVEN")
        self.assertFalse(fsm_partial["is_self_starting"])

        fsm_full = logic_verifier.check_fsm_transitions(
            {**{str(i): str((i + 1) % 12) for i in range(12)}, "12": "0", "13": "0", "14": "0", "15": "0"},
            initial_state="0",
        )
        self.assertEqual(fsm_full["physical_self_starting"], "PROVEN")
        self.assertTrue(fsm_full["is_self_starting"])

        # 6. UI removed Medium button & froze per-round think timer
        html_src = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('data-effort="medium"', html_src)
        self.assertIn("tk.endedAt", html_src)
        self.assertIn("/api/runs", html_src)

        # 7. Decoupled background Run + Resumable SSE + Subscriber disconnect survival + legacy medium -> low
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        port_mock = _find_free_port()
        captured_efforts: list[str] = []

        class _SlowMockLLMHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path == "/v1/models":
                    body = json.dumps({"data": [{"id": "mock-qwen4", "context_length": 131072}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                req_obj = json.loads(self.rfile.read(length).decode("utf-8"))
                captured_efforts.append(str(req_obj.get("reasoning_effort") or ""))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.end_headers()
                chunks = [
                    {"choices": [{"delta": {"reasoning_content": "先分析需求。"}}]},
                    {"choices": [{"delta": {"content": "第一段回答。"}}]},
                    {"choices": [{"delta": {"content": "第二段回答。"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}},
                ]
                for ch in chunks:
                    self.wfile.write(f"data: {json.dumps(ch, ensure_ascii=False)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    time.sleep(0.15)
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        mock_llm = ThreadingHTTPServer(("127.0.0.1", port_mock), _SlowMockLLMHandler)
        mock_t = threading.Thread(target=mock_llm.serve_forever, daemon=True)
        mock_t.start()
        port_app = _find_free_port()
        old_url = app_mod._STRATA_URL
        app_mod._STRATA_URL = f"http://127.0.0.1:{port_mock}"
        app_srv = ThreadingHTTPServer(("127.0.0.1", port_app), app_mod.AgentHTTPHandler)
        app_t = threading.Thread(target=app_srv.serve_forever, daemon=True)
        app_t.start()
        run_sid = f"run_{uuid.uuid4().hex[:8]}"
        try:
            base = f"http://127.0.0.1:{port_app}"
            st_c, created = _http_json(
                f"{base}/api/runs",
                method="POST",
                payload={"session_id": run_sid, "message": "你好", "reasoning_effort": "medium"},
            )
            self.assertEqual(st_c, 200)
            rid = created["run_id"]
            # Connect and read first 2 events then abruptly close client socket!
            req1 = urllib.request.Request(f"{base}/api/runs/{rid}/events?after=0")
            last_id = 0
            with NO_PROXY_OPENER.open(req1, timeout=5.0) as r1:
                for _ in range(12):
                    line = r1.readline().decode("utf-8", errors="replace").strip()
                    if line.startswith("id:"):
                        last_id = int(line[3:].strip())
                        if last_id >= 2:
                            break
            # Reconnect from last_id and verify background run completed & delivers remaining events including done!
            req2 = urllib.request.Request(f"{base}/api/runs/{rid}/events?after={last_id}")
            seen_events: list[str] = []
            with NO_PROXY_OPENER.open(req2, timeout=5.0) as r2:
                raw_rest = r2.read().decode("utf-8", errors="replace")
            for ln in raw_rest.splitlines():
                if ln.startswith("event:"):
                    seen_events.append(ln[6:].strip())
            self.assertIn("done", seen_events, f"Expected resumable stream to deliver done, got: {seen_events}")
            self.assertEqual(captured_efforts, ["low"], f"Legacy medium must map to low, got {captured_efforts}")
        finally:
            app_srv.shutdown()
            app_srv.server_close()
            mock_llm.shutdown()
            mock_llm.server_close()
            app_mod._STRATA_URL = old_url
            app_mod._delete_session(run_sid)

    def test_astra_round3_p0_p1_p2_hardening(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import app as app_mod
        import logic_verifier
        import simulator

        # P0-01: Real launcher_probe.py + cmd.exe execution against live HTTP server (0=activated, 2=draining, 1=closed)
        port_probe = _find_free_port()
        old_lc = app_mod._CLIENT_STATE.get("lifecycle")
        app_mod._CLIENT_STATE["lifecycle"] = "running"
        srv_p = ThreadingHTTPServer(("127.0.0.1", port_probe), app_mod.AgentHTTPHandler)
        threading.Thread(target=srv_p.serve_forever, daemon=True).start()
        try:
            r_act = subprocess.run(
                [str(PYTHON_EXE), str(PROJECT_ROOT / "launcher_probe.py"), "activate", str(port_probe)],
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(r_act.returncode, 0)
            r_live = subprocess.run(
                [str(PYTHON_EXE), str(PROJECT_ROOT / "launcher_probe.py"), "wait-live", str(port_probe)],
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(r_live.returncode, 0)
            # P1-07: DRAINING rejects both /api/activate (409 -> rc=2) and POST /api/runs (503)!
            with app_mod._CLIENT_LOCK:
                app_mod._CLIENT_STATE["lifecycle"] = "draining"
            r_drain = subprocess.run(
                [str(PYTHON_EXE), str(PROJECT_ROOT / "launcher_probe.py"), "activate", str(port_probe)],
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(r_drain.returncode, 2)
            st_d, body_d = _http_json(
                f"http://127.0.0.1:{port_probe}/api/runs",
                method="POST",
                payload={"session_id": "drain_test", "message": "hello"},
            )
            self.assertEqual(st_d, 503)
            self.assertEqual(body_d.get("code"), "SERVER_DRAINING")
        finally:
            with app_mod._CLIENT_LOCK:
                app_mod._CLIENT_STATE["lifecycle"] = old_lc or "running"
            srv_p.shutdown()
            srv_p.server_close()
        r_down = subprocess.run(
            [str(PYTHON_EXE), str(PROJECT_ROOT / "launcher_probe.py"), "activate", str(port_probe)],
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(r_down.returncode, 1)

        # P0-02: Atomic cross-process Strata lease fail-safe on corrupt JSON & live peer PID!
        lease_tmp = PROJECT_ROOT / "outputs" / f"_ut_lease_{uuid.uuid4().hex[:6]}.json"
        stopped_calls: list[tuple[str, str]] = []
        try:
            # Corrupt JSON -> MUST fail-safe (refuse to stop Strata)
            lease_tmp.write_text("{broken json", encoding="utf-8")
            res_corrupt = app_mod._update_strata_lease_file(
                "release_and_stop",
                owns_strata=True,
                cmd_path="fake.cmd",
                lease_file=lease_tmp,
                stop_fn=lambda c, p: stopped_calls.append((c, p)),
            )
            self.assertFalse(res_corrupt)
            self.assertEqual(stopped_calls, [])

            # Two live PIDs (current process + live child process) -> releasing one MUST NOT stop Strata!
            peer_proc = subprocess.Popen([str(PYTHON_EXE), "-c", "import time; time.sleep(10)"])
            try:
                lease_tmp.write_text(json.dumps({"users": [os.getpid(), peer_proc.pid], "owners": [os.getpid()]}), encoding="utf-8")
                res_shared = app_mod._update_strata_lease_file(
                    "release_and_stop",
                    owns_strata=True,
                    cmd_path="fake.cmd",
                    lease_file=lease_tmp,
                    stop_fn=lambda c, p: stopped_calls.append((c, p)),
                )
                self.assertFalse(res_shared)
                self.assertEqual(stopped_calls, [])
                rem = json.loads(lease_tmp.read_text(encoding="utf-8"))
                self.assertEqual(rem["users"], [peer_proc.pid])
            finally:
                peer_proc.kill()
                peer_proc.wait(timeout=5)
        finally:
            if lease_tmp.exists():
                lease_tmp.unlink()

        # P1-04 & P1-05: FSM counterexamples
        with self.assertRaises(logic_verifier.ExprError):
            logic_verifier.check_fsm_transitions({"0": "1", "1": "0"}, state_bits=4, state_domain=["0", "1"])
        with self.assertRaises(logic_verifier.ExprError):
            logic_verifier.check_fsm_transitions({"0": "1", "1": "2", "2": "0"}, state_bits=1)
        fsm_missing_edge = logic_verifier.check_fsm_transitions({"0": "1"}, state_bits=1)
        self.assertEqual(fsm_missing_edge["physical_self_starting"], "UNPROVEN")
        self.assertFalse(fsm_missing_edge["is_self_starting"])

        # P1-06 & P2-03: SEG7_CC connected to empty undriven nets MUST fail ERC (incomplete) + OUTPUT_UNDRIVEN!
        empty_seg_nl = {
            "title": "empty seg",
            "components": [{"id": "D1", "chip": "SEG7_CC", "unit": "A"}],
            "inputs": [],
            "outputs": [{"name": "OUT_A", "net": "za"}],
            "nets": [
                {"name": "GND", "nodes": ["GND", "D1.COM"]},
                {"name": "za", "nodes": ["D1.a"]},
                {"name": "zb", "nodes": ["D1.b"]},
                {"name": "zc", "nodes": ["D1.c"]},
                {"name": "zd", "nodes": ["D1.d"]},
                {"name": "ze", "nodes": ["D1.e"]},
                {"name": "zf", "nodes": ["D1.f"]},
                {"name": "zg", "nodes": ["D1.g"]},
            ],
        }
        erc_empty_seg = simulator.check_erc(empty_seg_nl)
        self.assertFalse(erc_empty_seg["ok"])
        self.assertGreater(erc_empty_seg["incomplete_count"], 0)
        self.assertIn("OUT_A->za(undriven)", erc_empty_seg["unresolved_outputs"])
        self.assertTrue(any("OUT_A" in w for w in app_mod._extract_semantic_warnings(erc_empty_seg)))

        # P2-01 & P2-02: Incremental 2-step multi-totem output short blocked + implicit connect_bus collision blocked
        sess_g = {"id": f"inc_guard_{uuid.uuid4().hex[:6]}", "lock": threading.Lock(), **app_mod._new_session_fields()}
        p_ok1, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1", "chip": "74HC191", "unit": "A"},
                    {"id": "G1", "chip": "74HC00", "unit": "A"},
                ],
                "connect": [{"net": "N_SHARED", "nodes": ["U1.Q0", "G1.A"]}],
            },
            sess_g,
        )
        self.assertTrue(p_ok1["ok"], p_ok1)
        p_bad2, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"connect": [{"net": "N_SHARED", "nodes": ["U1.Q1"]}]},
            sess_g,
        )
        self.assertFalse(p_bad2["ok"])
        self.assertIn("connect_bus", p_bad2["error"])

        # Implicit connect_bus default name U1_Q2 colliding with unrelated existing net U1_Q2 -> rejected!
        app_mod._execute_tool(
            "patch_netlist",
            {"connect": [{"net": "U1_Q2", "nodes": ["G1.B"]}]},
            sess_g,
        )
        p_col, _, _ = app_mod._execute_tool(
            "patch_netlist",
            {"connect_bus": [{"from": ["U1.Q2"], "to": ["G1.Y"]}]},
            sess_g,
        )
        self.assertFalse(p_col["ok"])
        self.assertIn("U1_Q2", p_col["error"])

        # P1-01 & P1-08: Stale Run A stop does NOT cancel Run B; deleting active session returns 409!
        gate_ev = threading.Event()
        port_mock2 = _find_free_port()

        class _GatedMockLLM(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path == "/v1/models":
                    body = json.dumps({"data": [{"id": "mock-qwen4", "context_length": 131072}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def do_POST(self):
                _ = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.end_headers()
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': '进行中'}}]}, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.flush()
                gate_ev.wait(timeout=4.0)
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': '完成'}, 'finish_reason': 'stop'}]}, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        m_srv = ThreadingHTTPServer(("127.0.0.1", port_mock2), _GatedMockLLM)
        threading.Thread(target=m_srv.serve_forever, daemon=True).start()
        port_app2 = _find_free_port()
        old_u2 = app_mod._STRATA_URL
        app_mod._STRATA_URL = f"http://127.0.0.1:{port_mock2}"
        a_srv = ThreadingHTTPServer(("127.0.0.1", port_app2), app_mod.AgentHTTPHandler)
        threading.Thread(target=a_srv.serve_forever, daemon=True).start()
        sid_iso = f"iso_{uuid.uuid4().hex[:8]}"
        try:
            base2 = f"http://127.0.0.1:{port_app2}"
            # Run A finishes immediately
            gate_ev.set()
            st_a, run_a = _http_json(f"{base2}/api/runs", method="POST", payload={"session_id": sid_iso, "message": "第一次"})
            self.assertEqual(st_a, 200)
            for _ in range(40):
                _, r_info = _http_json(f"{base2}/api/runs/{run_a['run_id']}")
                if r_info["run"]["done"]:
                    break
                time.sleep(0.05)
            # Start Run B (held open by gate_ev)
            gate_ev.clear()
            st_b, run_b = _http_json(f"{base2}/api/runs", method="POST", payload={"session_id": sid_iso, "message": "第二次"})
            self.assertEqual(st_b, 200)
            time.sleep(0.15)
            # Delete active session -> 409 SESSION_BUSY!
            st_del, del_body = _http_json(f"{base2}/api/sessions/delete", method="POST", payload={"session_id": sid_iso})
            self.assertEqual(st_del, 409)
            self.assertEqual(del_body.get("code"), "SESSION_BUSY")
            # Delayed stop for finished Run A -> idempotent 200 AND MUST NOT cancel Run B!
            st_sa, sa_body = _http_json(f"{base2}/api/runs/{run_a['run_id']}/stop", method="POST", payload={})
            self.assertEqual(st_sa, 200)
            self.assertTrue(sa_body.get("already_done"))
            gate_ev.set()
            for _ in range(40):
                _, rb_info = _http_json(f"{base2}/api/runs/{run_b['run_id']}")
                if rb_info["run"]["done"]:
                    break
                time.sleep(0.05)
            self.assertEqual(rb_info["run"]["status"], "completed", rb_info)
        finally:
            gate_ev.set()
            a_srv.shutdown()
            a_srv.server_close()
            m_srv.shutdown()
            m_srv.server_close()
            app_mod._STRATA_URL = old_u2
            app_mod._delete_session(sid_iso)

    def test_astra_round4_trim_compact_mutex_logic_fail_and_budget_guard(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import app as app_mod
        import logic_verifier

        # P1-01: 129-message trim archives dropped originals cleanly & display_messages has ZERO loss/duplication!
        msgs_129: list[dict[str, Any]] = [{"role": "user", "content": "最初设计需求：00-11计时器"}]
        for k in range(64):
            msgs_129.append({"role": "assistant", "content": f"步骤A_{k}"})
            msgs_129.append({"role": "user", "content": f"追问U_{k}"})
        self.assertEqual(len(msgs_129), 129)
        trimmed1, dropped1 = app_mod._trim_messages_with_archive(msgs_129, initial_user_request="最初设计需求：00-11计时器")
        self.assertGreater(len(dropped1), 0)
        self.assertLessEqual(len(trimmed1), app_mod.MAX_SESSION_MESSAGES)
        disp1 = app_mod._display_messages_from_session({"archived_messages": dropped1, "messages": trimmed1})
        self.assertEqual([m["content"] for m in disp1], [m["content"] for m in msgs_129])
        self.assertFalse(any(m.get("kind") == "trim_anchor" for m in disp1))

        # Trim -> Compact -> Display still preserves exact chronological history without synthetic anchor pollution
        comp_h, cinfo = app_mod._compact_history_messages(
            trimmed1, {}, keep_tail=4, use_llm=False, archived_prior=dropped1, initial_user_request="最初设计需求：00-11计时器"
        )
        self.assertTrue(cinfo["compacted"])
        arch2 = [*dropped1, *cinfo["archived_chunk"]]
        disp2 = app_mod._display_messages_from_session({"archived_messages": arch2, "messages": comp_h})
        orig_contents = [m["content"] for m in disp2 if m.get("kind") not in ("compaction_summary", "compaction_ack")]
        self.assertEqual(orig_contents, [m["content"] for m in msgs_129])

        # P0-01 & P1-02: Use REAL logic_verifier.run_verify_logic() outputs (dict trapped_cycles + counterexample)!
        real_fsm_trap = logic_verifier.run_verify_logic({
            "mode": "fsm_check",
            "transitions": {"00": "01", "01": "00", "10": "11", "11": "10"},
            "initial_state": "00",
            "state_bits": 2,
        })
        self.assertEqual(real_fsm_trap["physical_self_starting"], "DISPROVEN")
        self.assertIsInstance(real_fsm_trap["trapped_cycles"], dict)
        sig_fsm = app_mod._extract_failure_signature("verify_logic", real_fsm_trap, "fp1")
        self.assertTrue(sig_fsm.startswith("logic:fsm_trap:fp1:"), sig_fsm)

        real_eq1 = logic_verifier.run_verify_logic({"mode": "equiv", "expected": "A", "candidate": "B"})
        real_eq2 = logic_verifier.run_verify_logic({"mode": "equiv", "expected": "A", "candidate": "!A"})
        sig_eq1 = app_mod._extract_failure_signature("verify_logic", real_eq1, "fp1")
        sig_eq2 = app_mod._extract_failure_signature("verify_logic", real_eq2, "fp1")
        self.assertTrue(sig_eq1.startswith("logic:equiv:fp1:"), sig_eq1)
        self.assertTrue(sig_eq2.startswith("logic:equiv:fp1:"), sig_eq2)
        self.assertNotEqual(sig_eq1, sig_eq2, "Two distinct boolean counterexamples MUST yield distinct signatures")

        # P0-02: Corrupted and non-dict root lease files MUST fail acquire without overwriting and NEVER auto-stop!
        for bad_name, bad_payload in (("corrupt", "{"), ("listroot", "[]")):
            bad_lease = PROJECT_ROOT / "outputs" / f"_ut_{bad_name}_lease_{uuid.uuid4().hex[:6]}.json"
            stop_hits: list[tuple[str, str]] = []
            try:
                bad_lease.write_text(bad_payload, encoding="utf-8")
                acq_ok = app_mod._update_strata_lease_file(
                    "acquire", owns_strata=True, cmd_path="fake.cmd", lease_file=bad_lease
                )
                self.assertFalse(acq_ok, f"acquire must fail on {bad_name} lease")
                self.assertEqual(bad_lease.read_text(encoding="utf-8"), bad_payload, "must not overwrite corrupt lease")
                rel_ok = app_mod._update_strata_lease_file(
                    "release_and_stop",
                    owns_strata=True,
                    cmd_path="fake.cmd",
                    lease_file=bad_lease,
                    stop_fn=lambda c, p: stop_hits.append((c, p)),
                )
                self.assertFalse(rel_ok)
                self.assertEqual(stop_hits, [])
            finally:
                if bad_lease.exists():
                    bad_lease.unlink()

        # P1-01: Frontend must NOT reference undefined loadSession; defines reloadSessionFromServer
        html_txt_r5 = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("loadSession(", html_txt_r5)
        self.assertIn("async function reloadSessionFromServer(", html_txt_r5)

        # P1-03 & P1-04 & P2-02: Exact 96% integer boundary, negative telemetry rejection, mutual exclusion & deep clamp
        self.assertEqual(app_mod._detect_budget_cap_hit(2048, 1966, []), (False, 0.96))
        self.assertEqual(app_mod._detect_budget_cap_hit(2048, 1967, []), (True, 0.96))
        self.assertEqual(app_mod._detect_budget_cap_hit(2048, -1, []), (None, None))
        self.assertEqual(app_mod._detect_budget_cap_hit(2048, 2064, ["reasoning_budget_tokens"]), (None, None))
        # R16: Non-repeated cap hits keep/raise budget rather than strangling complex reasoning; repeated calls stay bounded!
        self.assertEqual(
            app_mod._select_auto_effort(3, "incomplete_wiring", 0, prev_hit_cap=True, prev_eng_progress=True, prev_any_progress=False, cap_no_progress_streak=1),
            ("wiring", 4096),
        )
        self.assertEqual(
            app_mod._select_auto_effort(3, "incomplete_wiring", 0, prev_hit_cap=True, prev_repeated_call=True),
            ("wiring", 3072),
        )
        # Persistent sim_fail enters deep (6144) cleanly without being clamped down to 3584
        self.assertEqual(
            app_mod._select_auto_effort(5, "sim_fail", 2, prev_hit_cap=True, prev_eng_progress=False, prev_any_progress=False, cap_no_progress_streak=2),
            ("deep", 6144),
        )
        self.assertEqual(
            app_mod._select_auto_effort(5, "sim_fail", 2, prev_hit_cap=None, prev_eng_progress=False, prev_any_progress=False, cap_no_progress_streak=2),
            ("deep", 6144),
        )
        self.assertEqual(app_mod._select_auto_effort(3, "incomplete_wiring", 0, nudge_kind="malformed_tool"), ("quick", 2048))
        self.assertEqual(app_mod._select_auto_effort(3, "incomplete_wiring", 0, nudge_kind="empty_reply"), ("quick", 2560))

        # P2-01 & P2-03: _snapshot_session(mutate_seq=False) does NOT bump persist_seq, and filters trim_anchor!
        sess_snap_t = {"id": "snap_r5", "lock": threading.Lock(), **app_mod._new_session_fields()}
        sess_snap_t["archived_messages"] = dropped1
        sess_snap_t["messages"] = trimmed1
        seq_before = sess_snap_t["persist_seq"]
        ro_snap = app_mod._snapshot_session(sess_snap_t, mutate_seq=False)
        self.assertEqual(sess_snap_t["persist_seq"], seq_before)
        self.assertFalse(any(m.get("kind") == "trim_anchor" for m in ro_snap["display_messages"]))
        self.assertEqual([m["content"] for m in ro_snap["display_messages"]], [m["content"] for m in msgs_129])

        # P2-04: simulate_netlist with real single ERC conflict sets draft_status="conflict" & conflict_count=1!
        sess_erc1 = {"id": "sim_c1", "lock": threading.Lock(), **app_mod._new_session_fields()}
        short_nl = {
            "title": "ShortTest",
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}, {"id": "U1B", "chip": "74HC04", "unit": "B"}],
            "inputs": [{"name": "A", "kind": "signal", "default": 0}],
            "outputs": [{"name": "Y", "net": "SHORT"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A", "U1B.A"]},
                {"name": "SHORT", "nodes": ["U1A.Y", "U1B.Y"]},
            ],
        }
        sim_c_res, _, sim_c_meta = app_mod._execute_tool("simulate_netlist", {"netlist": short_nl}, sess_erc1)
        self.assertFalse(sim_c_res["ok"])
        self.assertEqual(sim_c_res.get("draft_status"), "conflict")
        self.assertEqual(sim_c_meta.get("draft_status"), "conflict")
        self.assertEqual(sim_c_meta.get("conflict_count"), 1)

        # P1-04 (R16): Pre-draft plan budget stays steady at 4096 instead of shrinking during planning
        self.assertEqual(app_mod._select_auto_effort(2, "lookup_done", 0, has_draft=False, pre_draft_plan_count=0), ("plan", 4096))
        self.assertEqual(app_mod._select_auto_effort(3, "lookup_done", 0, has_draft=False, pre_draft_plan_count=1), ("plan", 4096))
        self.assertEqual(app_mod._select_auto_effort(4, "lookup_done", 0, has_draft=False, pre_draft_plan_count=2), ("plan", 4096))

        # P1-05: DLA_STRATA_LEASE_FILE rejects arbitrary non-lease filenames and accepts dedicated *lease*.json
        old_env = os.environ.get("DLA_STRATA_LEASE_FILE")
        try:
            os.environ["DLA_STRATA_LEASE_FILE"] = str(PROJECT_ROOT / "outputs" / "settings.json")
            self.assertEqual(app_mod._resolve_strata_lease_file(), app_mod.STRATA_LEASE_FILE)
            good_lease = PROJECT_ROOT / "outputs" / "_ut_custom_lease.json"
            os.environ["DLA_STRATA_LEASE_FILE"] = str(good_lease)
            self.assertEqual(app_mod._resolve_strata_lease_file(), good_lease)
        finally:
            if old_env is None:
                os.environ.pop("DLA_STRATA_LEASE_FILE", None)
            else:
                os.environ["DLA_STRATA_LEASE_FILE"] = old_env

        # P2-07: Uncancelled AttributeError propagates; parser/emit_sse bug is NOT masked by cancel_event!
        class _ErrResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                return self

            def __next__(self):
                raise AttributeError("unexpected_uncancelled_bug")

        orig_open = app_mod.NO_PROXY_OPENER.open
        app_mod.NO_PROXY_OPENER.open = lambda req, timeout=None: _ErrResp()
        try:
            with self.assertRaises(AttributeError):
                app_mod._stream_strata_completion([{"role": "user", "content": "hi"}], "low", lambda _e, _d: None)
        finally:
            app_mod.NO_PROXY_OPENER.open = orig_open

        # P2-08: INVALID_STATE_DOMAIN message handles too-many states accurately
        with self.assertRaises(logic_verifier.ExprError) as cm_dom:
            logic_verifier.check_fsm_transitions({"0": "1", "1": "0"}, state_bits=1, state_domain=["0", "1", "2"])
        self.assertIn("要求完整物理状态域包含 2 个不同状态，实际提供 3 个", str(cm_dom.exception))

        # P1-02: POST /api/compact returns HTTP 409 SESSION_BUSY while an active Run holds run_lock!
        gate_c = threading.Event()
        port_mc = _find_free_port()

        class _SlowCompactMock(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path == "/v1/models":
                    b = json.dumps({"data": [{"id": "mock-qwen4", "context_length": 131072}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(b)))
                    self.end_headers()
                    self.wfile.write(b)

            def do_POST(self):
                _ = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.end_headers()
                gate_c.wait(timeout=4.0)
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': '结束'}, 'finish_reason': 'stop'}]}, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        mc_srv = ThreadingHTTPServer(("127.0.0.1", port_mc), _SlowCompactMock)
        threading.Thread(target=mc_srv.serve_forever, daemon=True).start()
        port_ac = _find_free_port()
        old_uc = app_mod._STRATA_URL
        app_mod._STRATA_URL = f"http://127.0.0.1:{port_mc}"
        ac_srv = ThreadingHTTPServer(("127.0.0.1", port_ac), app_mod.AgentHTTPHandler)
        threading.Thread(target=ac_srv.serve_forever, daemon=True).start()
        sid_cmp_busy = f"cmp_busy_{uuid.uuid4().hex[:8]}"
        try:
            base_c = f"http://127.0.0.1:{port_ac}"
            st_r, run_r = _http_json(f"{base_c}/api/runs", method="POST", payload={"session_id": sid_cmp_busy, "message": "运行中"})
            self.assertEqual(st_r, 200)
            time.sleep(0.15)
            st_cmp, body_cmp = _http_json(f"{base_c}/api/compact", method="POST", payload={"session_id": sid_cmp_busy, "use_llm": False})
            self.assertEqual(st_cmp, 409)
            self.assertEqual(body_cmp.get("code"), "SESSION_BUSY")
            gate_c.set()
            for _ in range(40):
                _, r_st = _http_json(f"{base_c}/api/runs/{run_r['run_id']}")
                if r_st["run"]["done"]:
                    break
                time.sleep(0.05)
        finally:
            gate_c.set()
            ac_srv.shutdown()
            ac_srv.server_close()
            mc_srv.shutdown()
            mc_srv.server_close()
            app_mod._STRATA_URL = old_uc
            app_mod._delete_session(sid_cmp_busy)

    def test_ux_polish_steer_interrupt_segments_token_pills_and_sim_reset(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import app as app_mod

        # 1. Language detector ignores technical chip/pin IDs and catches real English prose
        self.assertFalse(app_mod._is_english_natural_prose("已连接 74HC191 的 CTEN_N、LOAD_N 与 74HC48 的 BI_RBO_N。"))
        self.assertTrue(app_mod._is_english_natural_prose("Now let me build the feedback decode logic for the counter."))
        self.assertFalse(app_mod._is_english_natural_prose("下面先接入 74HC161 时钟和复位脚。"))

        # 2. Unified milestone prose classifier
        self.assertEqual(app_mod._classify_round_display_kind(""), "empty")
        self.assertEqual(app_mod._classify_round_display_kind("下面先查一下芯片引脚。"), "transition")
        self.assertEqual(app_mod._classify_round_display_kind("Now let me simulate the current draft."), "transition")
        cp_txt = "## 当前阻塞原因\n- 74HC191 异步译码存在毛刺，周期为 1\n- 建议改用 74HC161 重建小时计数器"
        self.assertEqual(app_mod._classify_round_display_kind(cp_txt), "checkpoint")
        self.assertEqual(app_mod._classify_round_display_kind(cp_txt, prev_checkpoint_norm=" ".join(cp_txt.split())), "transition")
        self.assertEqual(app_mod._classify_round_display_kind("短回复", is_final=True), "final")

        # 3. Real HTTP same-Run generation-level interrupt + steer + inventory override + monotonic SSE seq + 409 RUN_FINISHED!
        gen1_started = threading.Event()
        gen1_release = threading.Event()
        received_prompts: list[list[dict[str, Any]]] = []
        port_ms = _find_free_port()

        class _SteerMockLLM(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path == "/v1/models":
                    b = json.dumps({"data": [{"id": "mock-qwen4", "context_length": 131072}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(b)))
                    self.end_headers()
                    self.wfile.write(b)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                req_obj = json.loads(raw.decode("utf-8"))
                call_idx = len(received_prompts)
                received_prompts.append(req_obj.get("messages") or [])
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.end_headers()
                if call_idx == 0:
                    # First generation streams thinking and waits so client can interrupt it mid-generation!
                    self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'reasoning_content': '正在思考第一版方案...'}}]}, ensure_ascii=False)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    gen1_started.set()
                    gen1_release.wait(timeout=5.0)
                    try:
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                    except Exception:
                        pass
                else:
                    # Second generation receives steered user message and finishes cleanly with reasoning_tokens telemetry!
                    ch1 = {"choices": [{"delta": {"reasoning_content": "收到用户插话，改用4片74HC191。"}}]}
                    ch2 = {
                        "choices": [{"delta": {"content": "已按你的插话要求调整方案。"}, "finish_reason": "stop"}],
                        "usage": {
                            "prompt_tokens": 120,
                            "completion_tokens": 45,
                            "completion_tokens_details": {"reasoning_tokens": 512},
                        },
                    }
                    self.wfile.write(f"data: {json.dumps(ch1, ensure_ascii=False)}\n\n".encode("utf-8"))
                    self.wfile.write(f"data: {json.dumps(ch2, ensure_ascii=False)}\n\n".encode("utf-8"))
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()

        ms_srv = ThreadingHTTPServer(("127.0.0.1", port_ms), _SteerMockLLM)
        threading.Thread(target=ms_srv.serve_forever, daemon=True).start()
        port_as = _find_free_port()
        old_us = app_mod._STRATA_URL
        app_mod._STRATA_URL = f"http://127.0.0.1:{port_ms}"
        as_srv = ThreadingHTTPServer(("127.0.0.1", port_as), app_mod.AgentHTTPHandler)
        threading.Thread(target=as_srv.serve_forever, daemon=True).start()
        sid_st = f"steer_{uuid.uuid4().hex[:8]}"
        try:
            base_s = f"http://127.0.0.1:{port_as}"
            st_c, created = _http_json(f"{base_s}/api/runs", method="POST", payload={"session_id": sid_st, "message": "设计12小时计时器"})
            self.assertEqual(st_c, 200)
            rid = created["run_id"]
            self.assertTrue(gen1_started.wait(timeout=5.0), "Gen 1 did not start")

            # Send interrupt steer mid-generation with inventory override & explicit client_msg_id
            st_s, s_body = _http_json(
                f"{base_s}/api/runs/{rid}/steer",
                method="POST",
                payload={"message": "直接改用4片74HC191来搭", "mode": "interrupt", "client_msg_id": "cid_test_1"},
            )
            self.assertEqual(st_s, 200, s_body)
            self.assertTrue(s_body.get("interrupted_now"), s_body)

            # Duplicate client_msg_id must be idempotent
            st_dup, dup_body = _http_json(
                f"{base_s}/api/runs/{rid}/steer",
                method="POST",
                payload={"message": "直接改用4片74HC191来搭", "mode": "steer", "client_msg_id": "cid_test_1"},
            )
            self.assertEqual(st_dup, 200)
            self.assertTrue(dup_body.get("duplicate"))

            # Wait for the SAME run to finish Round 2 cleanly
            for _ in range(60):
                _, r_st = _http_json(f"{base_s}/api/runs/{rid}")
                if r_st["run"]["done"]:
                    break
                time.sleep(0.05)
            self.assertEqual(r_st["run"]["status"], "completed", r_st)

            # Verify Round 2 received the steered user message & inventory override applied
            self.assertGreaterEqual(len(received_prompts), 2)
            r2_user_texts = [str(m.get("content") or "") for m in received_prompts[1] if m.get("role") == "user"]
            self.assertTrue(any("直接改用4片74HC191来搭" in t for t in r2_user_texts), r2_user_texts)

            # Replay SSE stream from 0 and verify monotonic seq + required steer/interrupt/round_end events
            with NO_PROXY_OPENER.open(urllib.request.Request(f"{base_s}/api/runs/{rid}/events?after=0"), timeout=5.0) as ev_r:
                raw_ev = ev_r.read().decode("utf-8", errors="replace")
            ev_ids = [int(ln[3:].strip()) for ln in raw_ev.splitlines() if ln.startswith("id:")]
            ev_names = [ln[6:].strip() for ln in raw_ev.splitlines() if ln.startswith("event:")]
            self.assertEqual(ev_ids, list(range(1, len(ev_ids) + 1)), "SSE seq must be strictly monotonic")
            for needed in ("steer_queued", "generation_interrupted", "steer_applied", "round_end", "done"):
                self.assertIn(needed, ev_names, f"Missing SSE event {needed} in {ev_names}")

            # Steer on finished Run returns 409 RUN_FINISHED
            st_fin, fin_body = _http_json(
                f"{base_s}/api/runs/{rid}/steer",
                method="POST",
                payload={"message": "太晚了", "mode": "steer"},
            )
            self.assertEqual(st_fin, 409)
            self.assertEqual(fin_body.get("code"), "RUN_FINISHED")

            # Verify persisted session has round_summaries & steered inventory override
            st_get, s_get = _http_json(f"{base_s}/api/sessions/{sid_st}")
            self.assertEqual(st_get, 200)
            self.assertEqual(s_get["session"]["inventory_overrides"].get("74HC191"), 4)
            self.assertGreaterEqual(len(s_get["session"].get("round_summaries") or []), 2)
        finally:
            gen1_release.set()
            as_srv.shutdown()
            as_srv.server_close()
            ms_srv.shutdown()
            ms_srv.server_close()
            app_mod._STRATA_URL = old_us
            app_mod._delete_session(sid_st)

        # 4. Frontend markers for P0 sim reset, token pills, segmented folding, and per-item interrupt buttons
        html_u = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        for marker in ("tok-cap-pill", "tok-actual-pill", "steerBtn", "SteerQueueStore", "steerQueue", "classifyRoundProse", "SEGMENT_MAX_ROUNDS", "renderThinkTokenPillsHtml", "当前版本尚未运行仿真"):
            self.assertIn(marker, html_u, f"Missing UI marker {marker}")


class TestReviewRegressions(unittest.TestCase):
    cycle = "\n\n".join([
        "再检查一下输出反馈。当前寄存器的输出由时钟上升沿更新，需要确认译码后的控制信号有没有再次改变。",
        "等等，先看一下使能条件。输入已经固定在有效电平，进位信号只影响下一级，当前一级应该能正常运行。",
        "重新推导一次状态变化。如果组合逻辑稳定以后控制输入仍然有效，异步装载会覆盖刚刚得到的计数结果。",
        "所以还要再检查反馈路径。先不要修改接线，确认状态表中的每一个采样点与时序图的关系是否一致。",
    ]) + "\n\n"

    def test_round17_pattern_chunking_and_protected_output(self):
        # Include verbatim Screenshot-2 style prose containing inline arrows (→) and chip bullets (- U4A.)
        screenshot2_cycle = (
            "仿真收敛但 U1/U2 仍卡死 0000 (load_events=0)。根因：反馈译码门输入接法仍有错误。\n"
            "检查当前接线：\n"
            "- U4A.A/B/C/D 接 MIN_ONES3/INV_Q2/MIN_ONES1/INV_Q0 → 模10 译码 10=1010 正确\n"
            "- U4B.A/B/C/D 接 INV_Q3/MIN_TENS1/MIN_TENS2/INV_Q0_TENS → 模6 译码 6=0110 正确\n"
            "检查 CTEN_N：接 GND (低有效计数使能) → 正确。D_U：接 VCC (加法计数) → 正确。\n"
            "问题：74HC191 的 LOAD_N 是异步置数，在状态 10/6 时触发置数，但计数应正常循环 0→1→…→9→0 (模10)。\n"
            "检查 event_diagnostics：U1/U2 load_events=0，说明反馈译码未触发。\n"
            "重新验证模10 译码：10=1010 → NAND(Q3, !Q2, Q1, !Q0)。当前接法正确。\n"
        )
        for replay in [
            (self.cycle * 120)[:18027],
            ''.join(self.cycle.replace('等等', f'等等{idx}') for idx in range(40)),
            screenshot2_cycle * 16,
        ]:
            for width in (1, 31, 4096, 18027):
                guard = app.VisibleRepetitionGuard()
                with self.assertRaises(app.GenerationLoopDetected):
                    for offset in range(0, len(replay), width):
                        guard.feed(replay[offset:offset+width])
                self.assertLess(offset, 3500)
        for body in ('| 输入 | 输出 |\n' * 100, '0 1 0 1\n' * 300,
                     'U2.1 → U3.2 连接到面包板的电源轨\n' * 150,
                     '引脚 3 数据输入 接至上一级输出\n' * 80, '```text\n'+self.cycle*10+'```',
                     ', '.join(map(str, range(1000)))):
            app.VisibleRepetitionGuard().feed(body, flush=True)

    @staticmethod
    def response(*deltas):
        import io
        lines = [json.dumps({"choices": [{"delta": delta}], "usage": {"completion_tokens_details": {
            "reasoning_tokens": 1}}}, ensure_ascii=False) for delta in deltas]
        return io.BytesIO((''.join('data: '+line+'\n\n' for line in lines)+'data: [DONE]\n\n').encode())

    @patch.object(app, "_get_model_name", return_value="offline")
    def test_stream_guard_and_tool_argument_separation(self, _model):
        call = {"index": 0, "id": "abc", "function": {"name": "lookup_chip",
                "arguments": json.dumps({"query": self.cycle * 10}, ensure_ascii=False)}}
        stream = self.response({"tool_calls": [call]})
        with patch.object(app.NO_PROXY_OPENER, "open", return_value=stream):
            result = app._stream_strata_completion([], "low", lambda *_: None)
        self.assertEqual(result["tool_calls"][0]["arguments"]["query"], self.cycle * 10)
        stream = self.response(*[{"content": self.cycle} for _ in range(100)])
        emitted = []
        with patch.object(app.NO_PROXY_OPENER, "open", return_value=stream), self.assertRaises(app.GenerationLoopDetected):
            app._stream_strata_completion([], "low", lambda _, data: emitted.append(data.get('delta', '')))
        self.assertTrue(stream.closed)
        self.assertLess(len(''.join(emitted)), 2000)

    def launch(self, *, start=False):
        sess = app._get_session('ut_'+uuid.uuid4().hex[:10])
        sess['run_lock'].acquire()
        with patch.object(threading.Thread, 'start') as mock_start:
            run = app._launch_background_run(sess=sess, user_message="查询芯片", turn_attachments=[],
                                             reasoning_effort="auto", theme="light", auto_save=False)
            mock_start.assert_called_once()
        self.addCleanup(app._RUNS.pop, run['id'], None)
        if start:
            with patch.object(app, '_check_strata_health', return_value={'strata_ready': True}):
                app._run_agent_worker(run=run, sess=sess, user_message="查询芯片", turn_attachments=[],
                                      reasoning_effort="auto", theme="light", auto_save=False)
        else:
            self.addCleanup(sess['run_lock'].release)
        return run, sess

    def test_worker_retry_and_pause(self):
        for repeat in (True, False):
            requests = []
            def respond(req, **kwargs):
                requests.append(json.loads(req.data)['messages'])
                if len(requests) == 1 or repeat:
                    return self.response({"tool_calls": [{"index": 0, "function": {"name":"lookup_chip", "arguments":"{"}}]},
                                         {"content": self.cycle * 16})
                return self.response({"content": "已完成。"})
            with patch.object(app.NO_PROXY_OPENER, 'open', side_effect=respond):
                run, sess = self.launch(start=True)
            # With bounded auto-recovery (MAX_SAME_CAUSE_AUTO_RECOVERIES=2), permanent loop stops after 3 rounds (6 requests)
            expected_reqs = 2 * (1 + app.MAX_SAME_CAUSE_AUTO_RECOVERIES) if repeat else 2
            self.assertEqual(len(requests), expected_reqs, run['error'])
            self.assertEqual(requests[0], requests[1][:-1])
            self.assertNotIn('再检查一下', str(sess['messages']) + str(requests))
            events = [name for _, name, _ in run['events']]
            self.assertNotIn('tool_start', events)
            # R17: NEVER blank-wipe visible user prose with content_replace("")!
            self.assertFalse(any(name == 'content_replace' and not (ev or {}).get('content') for _, name, ev in run['events']))
            self.assertEqual(events.count('generation_aborted'), expected_reqs if repeat else 1)
            self.assertEqual(run['status'], 'paused' if repeat else 'completed', run['error'])

    def test_long_period_and_three_approximate_cycles(self):
        long_cycle = ''.join(f"步骤{number}：{uuid.uuid5(uuid.NAMESPACE_DNS, str(number))}。" for number in range(70))
        for value in (long_cycle*3, ''.join(self.cycle.replace('等等', f'等等{number}') for number in range(3))):
            with self.assertRaises(app.GenerationLoopDetected):
                app.VisibleRepetitionGuard().feed(value, flush=True)

    def test_reasoning_health(self):
        replies = [self.response({"tool_calls": [{"index":0, "id":chip, "function":{
            "name":"lookup_chip", "arguments":json.dumps({"query":chip})}}]}) for chip in ['74HC00','74HC04']]
        replies.append(self.response({"content":"查询完成。"}))
        with patch.object(app.NO_PROXY_OPENER, 'open', side_effect=replies):
            run, sess = self.launch(start=True)
        self.assertEqual(run['status'], 'completed', run['error'])
        for field in ('round_telemetry', 'round_summaries', 'turn_history'):
            self.assertTrue(sess[field][-1]['reasoning_degraded'], field)
        self.assertEqual(sess['turn_history'][-1]['below_cap_rounds'], 0)

    def test_readonly_rev26_feedback_and_order(self):
        path = SOURCE_ROOT / 'outputs/sessions/s_dxqbvhxb.json'
        if not path.exists():
            self.skipTest('local read-only fixture not installed')
        source = json.loads(path.read_text('utf8'))
        net = next((cp['netlist'] for cp in source['draft_checkpoints'] if cp['rev'] == 26), None)
        if not net:
            self.assertEqual(source['netlist_rev'], 26)
            net = source['draft_netlist']
        nets = {wire['name']:wire['nodes'] for wire in net['nets']}
        for direction, values, loads in [(1, [0,15,14,13,12,11], 2), (0, list(range(10)), 1)]:
            if not direction:
                for pin in ('U1.D_U', 'U2.D_U'):
                    nets['VCC'].remove(pin)
                    nets['GND'].append(pin)
            result = simulator.simulate_netlist(net)
            self.assertTrue(result['ok'])
            self.assertEqual([int(row['regs']['U1'], 2) for row in result['states'] if row['phase']=='run'],
                             (values*3)[:16])
            event = result['event_diagnostics']['registers']['U1']
            self.assertEqual(event['state_changes'], 16+loads)
            for field in ('load_events', 'async_load_state_changes', 'same_phase_reload'):
                self.assertEqual(event[field], loads)
            facts = str(app._build_seq_diagnostics(result))
            self.assertIn('COUNTER_TRANSIENT_RELOAD', facts)
            self.assertIn(f'D_U={direction}', facts)
            net['components'].reverse()
            reverse = simulator.simulate_netlist(net)
            self.assertEqual(result['states'], reverse['states'])

    def test_modulo_feedback_and_down_counter(self):
        for bit in (0, 2, None):
            net = {"title":"counter", "components":[{"id":"U1", "chip":"74HC191", "unit":"A"}],
                   "inputs":[{"name":"CLK", "kind":"clock"}],
                   "outputs":[{"name":f"Q{idx}", "net":f"Q{idx}"} for idx in range(4)],
                   "nets":[{"name":"CLK", "nodes":["CLK","U1.CLK"]},
                           {"name":"GND", "nodes":["GND","U1.CTEN_N",*[f"U1.D{idx}" for idx in range(4)]]},
                           *[{"name":f"Q{idx}","nodes":[f"U1.Q{idx}"]} for idx in range(4)]]}
            if bit is not None:
                net["components"].append({"id":"U2", "chip":"74HC04", "unit":"A"})
                net["nets"][1]["nodes"].append("U1.D_U")
                net["nets"][2+bit]["nodes"].append("U2.A")
                net["nets"].append({"name":"LOAD", "nodes":["U2.Y", "U1.LOAD_N"]})
            else:
                net["nets"].append({"name":"VCC", "nodes":["VCC", "U1.LOAD_N", "U1.D_U"]})
            result = simulator.simulate_netlist(net, reset_cycles=0)
            self.assertTrue(result['ok'], str(result.get('errors'))[:200])
            events = result['event_diagnostics']
            self.assertEqual(events['registers']['U1']['load_events'], {0:16,2:4,None:0}[bit])
            self.assertEqual('COUNTER_NO_VISIBLE_PROGRESS' in str(events), bit == 0)
            self.assertEqual('COUNTER_TRANSIENT_RELOAD' in str(events), bit is not None)
            expected = [(-idx)%16 if bit is None else idx%(1<<bit) for idx in range(16)]
            self.assertEqual([int(row['regs']['U1'],2) for row in result['states'] if row['phase']=='run'],expected)

    def test_segment_reducer_and_gate(self):
        classify = app._classify_round_display_kind
        self.assertEqual(classify('冲突已修复，下面进行仿真检查根因。'), 'transition')
        self.assertEqual(classify('仿真首次完成。', milestone=True), 'checkpoint')
        self.assertEqual(classify('请确认是否更换方案？'), 'checkpoint')
        for count in range(6):
            self.assertEqual(classify('已完成主要模块验证。', engineering_progress=True,
                                      completed_since_checkpoint=count), 'transition' if count < 4 else 'checkpoint')
        html = WEB_INDEX.read_text('utf8')
        self.assertNotIn('interruptBtn', html)
        reducer = html[html.index('  const SEGMENT_MAX_ROUNDS'):html.index('  function classifyRoundProse')]
        store = html[html.index('  class SteerQueueStore'):html.index('  const steerStore')]
        subprocess.run(['node','-'], input=reducer+store+"""
const assert = require('node:assert/strict');
function replay(live, n, m) {
  const builder = new RoundSegments(), segments = [];
  let current = null;
  const close = () => {current = null};
  const ensure = () => {if (!current) segments.push(current = {}); return current};
  for (let round=1; round<=n; round++) {
    builder.begin('turn',round,current,close,ensure);
    if(live) builder.begin('turn',round,current,close,ensure);
    for(let id=0;id<m;id++) {
      assert(builder.tool('turn', round, id));
      assert(!builder.tool('turn', round, id));
    }
    builder.end(round%3===0?'checkpoint':'transition', close);
  }
  return segments.map(seg=>[seg.roundIds.size,seg.toolIds.size]);
}
assert.deepEqual(replay(true,16,1),replay(false,16,1));
assert.deepEqual(replay(true,16,1).reduce(([a,b],[c,d])=>[a+c,b+d],[0,0]),[16,16]);
assert.deepEqual(replay(true,1,3),[[1,3]]);
const queue = new SteerQueueStore(); queue.render=()=>{};
queue.reset('r',[{client_msg_id:'k',version:2,status:'interrupt_requested'}]);
for (const version of [1,4,3]) queue.merge('r',{client_msg_id:'k',version});
assert.equal(queue.items.get('k').version,4);
""", text=True, encoding='utf8', check=True)

    def test_queue_api_and_snapshot(self):
        from http.server import ThreadingHTTPServer
        run, sess = self.launch()
        run['phase'] = 'executing_tools'
        with ThreadingHTTPServer(('127.0.0.1',0), app.AgentHTTPHandler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                root = f'http://127.0.0.1:{server.server_port}/api'
                url = root+'/runs/'+run['id']+'/steer'
                for key in ('a','b','c'):
                    self.assertEqual(_http_json(url,'POST',{'message':key,'client_msg_id':key})[0],200)
                conflict = _http_json(url,'POST',{'message':'changed','client_msg_id':'a'})
                self.assertEqual((conflict[0], conflict[1]['code']), (409,'ID_CONFLICT'))
                upgraded = _http_json(url+'/b/interrupt','POST',{})[1]
                self.assertFalse(upgraded['interrupt_dispatched'])
                self.assertEqual(upgraded['effective_at'], 'next_safe_boundary')
                for _ in range(2):
                    self.assertEqual(_http_json(url+'/c','DELETE')[1]['status'], 'cancelled')
                snap = _http_json(url)[1]
                active = _http_json(root+'/sessions/'+sess['id'])[1]['session']['active_run']
                for field in ('steer_queue','queue_revision','snapshot_seq'):
                    self.assertEqual(active[field], snap[field])
                for key in ('a','b'):
                    item = app._claim_steer(run)
                    self.assertEqual(item['client_msg_id'],key)
                    self.assertEqual(_http_json(url+'/'+key,'DELETE')[1]['code'],'ALREADY_CLAIMED')
                    app._steer_transition(run,item,'applied')
                    self.assertEqual(_http_json(url+'/'+key,'DELETE')[1]['code'],'ALREADY_APPLIED')
                    self.assertEqual(_http_json(url,'POST',{'message':key,'client_msg_id':key})[1]['status'],'applied')
            finally:
                server.shutdown()
                thread.join()

    def test_races_generation_stop(self):
        run, _ = self.launch()
        run.update(phase='generating', generation_id=3)
        request = app._steer_request
        request(run,'old','enqueue','hello')
        self.assertEqual(request(run,'old','interrupt',generation_id=2)[1]['code'],'STALE_GENERATION')
        self.assertFalse(run['interrupt_event'].is_set())
        entered, release = threading.Event(), threading.Event()
        class Response:
            def close(self):
                entered.set()
                release.wait(2)
        run['active_resp'] = Response()
        thread = threading.Thread(target=request,args=(run,'old','interrupt'))
        thread.start()
        self.assertTrue(entered.wait(1))
        with run['state_lock']:
            self.assertTrue(run['interrupt_event'].is_set())
            self.assertFalse(release.is_set())
            run.update(generation_id=4,interrupt_event=threading.Event(),active_resp=None)
        release.set()
        thread.join()
        request(run,'old','interrupt')
        self.assertFalse(run['interrupt_event'].is_set())
        request(run,'old','cancel')
        for index in range(30):
            key = str(index)
            request(run,key,'enqueue',key)
            request(run,key,'interrupt')
            barrier = threading.Barrier(2)
            worker = threading.Thread(target=lambda: (barrier.wait(), app._claim_steer(run)))
            worker.start()
            barrier.wait()
            status, reply = request(run,key,'cancel')
            worker.join()
            self.assertIn((status,reply['status']),[(409,'claimed'),(200,'cancelled')])
            events = [name for _,name,data in run['events'] if data['client_msg_id']==key]
            self.assertEqual(events, ['steer_queued','steer_upgraded','steer_'+reply['status']])
        request(run,'stop','enqueue','pending')
        request(run,'stop','interrupt')
        request(run,'tail','enqueue','tail')
        app._cancel_run(run)
        self.assertEqual(run['phase'],'stopping')
        self.assertEqual(run['steer_items']['tail']['reason'], 'stopped')
        self.assertEqual(run['steer_items']['stop']['reason'],'stopped')
        self.assertEqual(request(run,'new','enqueue','new')[0],409)
        self.assertEqual(request(run,'stop','interrupt')[0],409)
        self.assertIsNone(app._claim_steer(run))


class TestGeneralSemanticsAndPrecheck(unittest.TestCase):
    """Circuit-agnostic regression tests for summarize_netlist_semantics, assertion precheck, and validation tiers."""

    @staticmethod
    def _full_adder_netlist():
        return {
            "title": "1位全加器",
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
                {"name": "Ci", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "S", "net": "S"}, {"name": "Co", "net": "Co"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A", "U2A.A"]},
                {"name": "B", "nodes": ["B", "U1A.B", "U2A.B"]},
                {"name": "Ci", "nodes": ["Ci", "U1B.B", "U2B.B"]},
                {"name": "P", "nodes": ["U1A.Y", "U1B.A", "U2B.A"]},
                {"name": "S", "nodes": ["U1B.Y"]},
                {"name": "N1", "nodes": ["U2A.Y", "U2C.A"]},
                {"name": "N2", "nodes": ["U2B.Y", "U2C.B"]},
                {"name": "Co", "nodes": ["U2C.Y"]},
            ],
        }

    @staticmethod
    def _lfsr3_netlist():
        return {
            "title": "3位LFSR",
            "components": [
                {"id": "U1A", "chip": "74HC74", "unit": "A"},
                {"id": "U1B", "chip": "74HC74", "unit": "B"},
                {"id": "U2A", "chip": "74HC74", "unit": "A"},
                {"id": "U3A", "chip": "74HC86", "unit": "A"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
            ],
            "outputs": [{"name": "Q0", "net": "Q0"}, {"name": "Q1", "net": "Q1"}, {"name": "Q2", "net": "Q2"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK", "U1B.CLK", "U2A.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1A.PRE_N", "U1B.CLR_N", "U2A.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.CLR_N", "U1B.PRE_N", "U2A.PRE_N"]},
                {"name": "Q0", "nodes": ["U1A.Q", "U3A.B"]},
                {"name": "Q1", "nodes": ["U1B.Q", "U1A.D"]},
                {"name": "Q2", "nodes": ["U2A.Q", "U1B.D", "U3A.A"]},
                {"name": "FB", "nodes": ["U3A.Y", "U2A.D"]},
            ],
        }

    def test_semantics_combinational_lfsr_shift_and_broken_drafts(self):
        import logic_verifier
        # 1. Pure combinational full adder
        fa_sem = simulator.summarize_netlist_semantics(self._full_adder_netlist())
        self.assertEqual(fa_sem["outputs"]["S"], "A ^ B ^ Ci")
        self.assertNotIn("sequential_devices", fa_sem)
        for a in (0, 1):
            for b in (0, 1):
                for ci in (0, 1):
                    ast, _ = logic_verifier.parse_bool_expr(fa_sem["outputs"]["Co"])
                    self.assertEqual(logic_verifier.eval_bool_ast(ast, {"A": a, "B": b, "Ci": ci}), int((a + b + ci) >= 2))

        # 2. 3-bit LFSR (74HC74 + 74HC86)
        lfsr_sem = simulator.summarize_netlist_semantics(self._lfsr3_netlist())
        self.assertEqual(lfsr_sem["sequential_devices"]["U1A"]["PRE_N"], "RST_N")
        self.assertEqual(lfsr_sem["sequential_devices"]["U1B"]["CLR_N"], "RST_N")
        self.assertEqual(lfsr_sem["sequential_devices"]["U2A"]["D"], "U1A.Q ^ U2A.Q")
        self.assertEqual(
            lfsr_sem["cross_stage_dependencies"],
            ["U1A -> U2A.D", "U1B -> U1A.D", "U2A -> U1B.D"],
        )

        # 3. 74HC194 shift register
        sr = {
            "title": "右移寄存器",
            "components": [{"id": "U1", "chip": "74HC194", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "DIN", "kind": "signal", "default": 1}],
            "outputs": [{"name": "Q3", "net": "Q3"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.S0"]},
                {"name": "GND", "nodes": ["GND", "U1.S1", "U1.DSL", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "DIN", "nodes": ["DIN", "U1.DSR"]},
                {"name": "Q3", "nodes": ["U1.Q3"]},
            ],
        }
        sr_sem = simulator.summarize_netlist_semantics(sr)
        self.assertEqual(sr_sem["sequential_devices"]["U1"]["mode"], "SHIFT_RIGHT(S1=0,S0=1)")
        self.assertEqual(sr_sem["sequential_devices"]["U1"]["DSR"], "DIN")

        # 4. Partial/cyclic draft must never raise
        broken = {
            "title": "断线振荡草稿",
            "components": [
                {"id": "G1", "chip": "74HC04", "unit": "A"},
                {"id": "U1", "chip": "74HC191", "unit": "A"},
            ],
            "inputs": [],
            "outputs": [{"name": "OSC", "net": "LOOP"}],
            "nets": [{"name": "LOOP", "nodes": ["G1.A", "G1.Y", "U1.LOAD_N"]}],
        }
        br_sem = simulator.summarize_netlist_semantics(broken)
        self.assertIn("comb_cycle", br_sem["outputs"]["OSC"])
        self.assertEqual(br_sem["sequential_devices"]["U1"]["direction"], "FLOATING")

        # 5. Read-only real session rev26 structural facts (general rules, zero timer hardcoding)
        path = SOURCE_ROOT / "outputs/sessions/s_dxqbvhxb.json"
        if path.exists():
            src = json.loads(path.read_text(encoding="utf-8"))
            sem26 = simulator.summarize_netlist_semantics(src["draft_netlist"])
            self.assertEqual(sem26["sequential_devices"]["U1"]["direction"], "DOWN(D_U=1)")
            self.assertEqual(sem26["sequential_devices"]["U1"]["async_load"], "active(0) when U1 in {10}")
            self.assertEqual(sem26["sequential_devices"]["U2"]["async_load"], "active(0) when U2 in {6}")
            self.assertEqual(sem26["sequential_devices"]["U3"]["sync_load"], "active(0) when U3 in {15}")
            self.assertIn("self U3.Q", sem26["sequential_devices"]["U3"]["load_data"])
            self.assertEqual(sem26["cross_stage_dependencies"], [])
            notes_joined = "\n".join(sem26.get("structural_notes") or [])
            self.assertIn("DEC3 与 DEC4", notes_joined)
            self.assertIn("RCO_TO_MIN_TENS", notes_joined)

    def test_assertion_precheck_and_validation_tier_honesty(self):
        sid = "ut_sem_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)

        fa = self._full_adder_netlist()
        # 1. Precheck rejects bad assertions BEFORE running simulation or mutating draft
        bad_res, _, bad_meta = app._execute_tool(
            "simulate_netlist",
            {"netlist": fa, "assertions": [{"type": "period", "expected": 8}]},
            sess,
        )
        self.assertFalse(bad_res["ok"])
        self.assertEqual(bad_res["code"], "ASSERTION_BINDING_ERROR")
        self.assertEqual(bad_res["available_outputs"], ["S", "Co"])
        self.assertEqual(sess["netlist_rev"], 0)
        self.assertEqual(sess["failed_spec_keys"], [])
        self.assertFalse(bad_meta["ok"])

        # 2. Simulate full adder WITHOUT assertions -> SIM_ONLY tier, honest banner & semantics attached
        sim_res, _, _ = app._execute_tool("simulate_netlist", {"netlist": fa}, sess)
        self.assertTrue(sim_res["ok"])
        self.assertEqual(sim_res["circuit_semantics"]["outputs"]["S"], "A ^ B ^ Ci")
        self.assertIn("尚未执行独立功能断言", sim_res["hint"])

        st_sim, _, _ = app._execute_tool("get_netlist_state", {}, sess)
        self.assertEqual(st_sim["validation_tier"], "SIM_ONLY")
        self.assertEqual(st_sim["spec_validated_rev"], -1)
        self.assertEqual(st_sim["circuit_semantics"]["outputs"]["S"], "A ^ B ^ Ci")

        banner_sim = app._format_draft_checkpoint_banner(
            sess["draft_netlist"],
            sess["artifacts"],
            netlist_rev=sess["netlist_rev"],
            validated_rev=sess["validated_rev"],
            spec_validated_rev=sess["spec_validated_rev"],
        )
        self.assertIn("仅完成基础仿真收敛", banner_sim)

        # 3. Bad reg_range on sequential LFSR rejected immediately with available_regs list
        lfsr = self._lfsr3_netlist()
        bad_seq, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": lfsr, "cycles": 512, "assertions": [{"type": "reg_range", "reg": "U99", "min": 0, "max": 1}]},
            sess,
        )
        self.assertEqual(bad_seq["code"], "ASSERTION_BINDING_ERROR")
        self.assertIn("U1A", bad_seq["available_regs"])
        # Draft remained at full adder rev 1 because precheck fired before session mutation!
        self.assertEqual(sess["netlist_rev"], 1)

        # 4. Simulate full adder WITH passing assertions -> SPEC_PASS tier & honest banner
        spec_res, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "assertions": [
                    {"type": "truth_table_expr", "output": "S", "expr": "A ^ B ^ Ci"},
                    {"type": "truth_table_expr", "output": "Co", "expr": "(A & B) | (A & Ci) | (B & Ci)"},
                ]
            },
            sess,
        )
        self.assertTrue(spec_res["ok"])
        self.assertEqual(spec_res["validation_status"], "SPEC_PASS")
        st_spec, _, _ = app._execute_tool("get_netlist_state", {}, sess)
        self.assertEqual(st_spec["validation_tier"], "SPEC_PASS")
        self.assertEqual(st_spec["spec_validated_rev"], sess["netlist_rev"])
        banner_spec = app._format_draft_checkpoint_banner(
            sess["draft_netlist"],
            sess["artifacts"],
            netlist_rev=sess["netlist_rev"],
            validated_rev=sess["validated_rev"],
            spec_validated_rev=sess["spec_validated_rev"],
        )
        self.assertIn("SPEC_PASS", banner_spec)

        # 5. Modifying netlist via patch_netlist MUST clear spec_validated_rev
        app._execute_tool(
            "patch_netlist",
            {"add_components": [{"id": "U3A", "chip": "74HC04", "unit": "A"}], "validate": "none"},
            sess,
        )
        self.assertEqual(sess["spec_validated_rev"], -1)
        st_after, _, _ = app._execute_tool("get_netlist_state", {}, sess)
        self.assertEqual(st_after["validation_tier"], "UNVALIDATED")

        # 6. Subcircuit precheck also catches unknown reg cleanly
        app._execute_tool("simulate_netlist", {"netlist": lfsr, "cycles": 12}, sess)
        sub_bad, _, _ = app._execute_tool(
            "simulate_subcircuit",
            {"scope": ["U1A"], "boundary_inputs": {"CLK": "clock", "RST_N": 1, "Q1": 1}, "assertions": [{"type": "reg_range", "reg": "U2A", "min": 0, "max": 1}]},
            sess,
        )
        self.assertEqual(sub_bad["code"], "ASSERTION_BINDING_ERROR")
        self.assertIn("U1A", sub_bad["available_regs"])
        self.assertNotIn("U2A", sub_bad["available_regs"])

    def test_astra_round8_p1_p2_hardening(self):
        import logic_verifier
        # P1-01: 74HC244 tristate [0, Z] and unpulled 74HC03 [Z, 0] must NEVER collapse to const 0
        tri_nl = {
            "title": "244三态",
            "components": [{"id": "U1A", "chip": "74HC244", "unit": "A"}],
            "inputs": [{"name": "A", "kind": "signal", "default": 0}],
            "outputs": [{"name": "F", "net": "F"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.OE_N"]},
                {"name": "GND", "nodes": ["GND", "U1A.A0", "U1A.A1", "U1A.A2", "U1A.A3"]},
                {"name": "F", "nodes": ["U1A.Y0"]},
            ],
        }
        self.assertIn("partial(", simulator.summarize_netlist_semantics(tri_nl)["outputs"]["F"])

        od_unpulled = {
            "title": "03无上拉",
            "components": [{"id": "U1A", "chip": "74HC03", "unit": "A"}],
            "inputs": [{"name": "A", "kind": "signal", "default": 0}],
            "outputs": [{"name": "F", "net": "F"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A", "U1A.B"]},
                {"name": "F", "nodes": ["U1A.Y"]},
            ],
        }
        self.assertIn("partial(", simulator.summarize_netlist_semantics(od_unpulled)["outputs"]["F"])

        # P1-02: 74HC03 + PULLUP, 74HC03 + RES->VCC, 74HC04 + series RES, and input A on net named N
        od_pullup = {
            "title": "03上拉",
            "components": [
                {"id": "U1A", "chip": "74HC03", "unit": "A"},
                {"id": "PU1", "chip": "PULLUP", "unit": ""},
            ],
            "inputs": [{"name": "A", "kind": "signal", "default": 0}],
            "outputs": [{"name": "F", "net": "F"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A", "U1A.B"]},
                {"name": "F", "nodes": ["U1A.Y", "PU1.OUT"]},
            ],
        }
        self.assertEqual(simulator.summarize_netlist_semantics(od_pullup)["outputs"]["F"], "~A")

        series_res = {
            "title": "串联电阻",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "R1", "chip": "RES", "unit": ""},
            ],
            "inputs": [{"name": "A", "kind": "signal", "default": 0}],
            "outputs": [{"name": "F", "net": "F"}],
            "nets": [
                {"name": "N_IN", "nodes": ["A", "U1A.A"]},
                {"name": "MID", "nodes": ["U1A.Y", "R1.P1"]},
                {"name": "F", "nodes": ["R1.P2"]},
            ],
        }
        self.assertEqual(simulator.summarize_netlist_semantics(series_res)["outputs"]["F"], "~A")

        # P2-01 + P2-02 + P2-03: partial Q0->D0 feedback, 194 CLR_N / 374 OE_N deps, non-complementary 74HC74
        partial_fb = {
            "title": "局部自反馈与跨级控制",
            "components": [
                {"id": "U1", "chip": "74HC191", "unit": "A"},
                {"id": "U2", "chip": "74HC194", "unit": "A"},
                {"id": "U3", "chip": "74HC374", "unit": "A"},
                {"id": "U4A", "chip": "74HC74", "unit": "A"},
                {"id": "G1A", "chip": "74HC86", "unit": "A"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "P", "kind": "signal", "default": 1},
                {"name": "C", "kind": "signal", "default": 1},
            ],
            "outputs": [{"name": "FX", "net": "FX"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK", "U2.CLK", "U3.CLK", "U4A.CLK"]},
                {"name": "GND", "nodes": ["GND", "U1.D_U", "U1.CTEN_N", "U1.D1", "U1.D2", "U1.D3", "U2.S1", "U2.DSL", "U2.D0", "U2.D1", "U2.D2", "U2.D3", "U3.D0", "U3.D1", "U3.D2", "U3.D3", "U3.D4", "U3.D5", "U3.D6", "U3.D7", "U4A.D"]},
                {"name": "VCC", "nodes": ["VCC", "U1.LOAD_N", "U2.S0", "U2.DSR"]},
                {"name": "Q0_FB", "nodes": ["U1.Q0", "U1.D0"]},
                {"name": "P_NET", "nodes": ["P", "U4A.PRE_N"]},
                {"name": "C_NET", "nodes": ["C", "U4A.CLR_N"]},
                {"name": "FFQ", "nodes": ["U4A.Q", "U2.CLR_N", "U3.OE_N", "G1A.A"]},
                {"name": "FFQN", "nodes": ["U4A.Q_N", "G1A.B"]},
                {"name": "FX", "nodes": ["G1A.Y"]},
            ],
        }
        p_sem = simulator.summarize_netlist_semantics(partial_fb)
        notes_p = "\n".join(p_sem.get("structural_notes") or [])
        self.assertIn("D0<-Q0", notes_p)
        self.assertNotIn("全部并行数据端", notes_p)
        self.assertIn("U4A -> U2.CLR_N", p_sem["cross_stage_dependencies"])
        self.assertIn("U4A -> U3.OE_N", p_sem["cross_stage_dependencies"])
        self.assertNotEqual(p_sem["outputs"]["FX"], "const 1")

        # P1-03 + P2-05: Subcircuit precheck uses REAL sub_netlist ports & dotted boundary input expressions work!
        sid = "ut_r8_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        chain2 = {
            "title": "两级反相",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "U1B", "chip": "74HC04", "unit": "B"},
            ],
            "inputs": [{"name": "A", "kind": "signal", "default": 0}],
            "outputs": [{"name": "F", "net": "Y"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A"]},
                {"name": "M", "nodes": ["U1A.Y", "U1B.A"]},
                {"name": "Y", "nodes": ["U1B.Y"]},
            ],
        }
        app._execute_tool("simulate_netlist", {"netlist": chain2}, sess)
        sub_ok, _, _ = app._execute_tool(
            "simulate_subcircuit",
            {"scope": ["U1A"], "assertions": [{"type": "truth_table_expr", "output": "M", "expr": "~a"}]},
            sess,
        )
        self.assertTrue(sub_ok["ok"], sub_ok)
        self.assertEqual(sub_ok["validation_status"], "SPEC_PASS")

        sub_out_bad, _, _ = app._execute_tool(
            "simulate_subcircuit",
            {"scope": ["U1A"], "assertions": [{"type": "truth_table_expr", "output": "F", "expr": "~A"}]},
            sess,
        )
        self.assertEqual(sub_out_bad["code"], "ASSERTION_BINDING_ERROR")

        # Dotted boundary input name (U1.Q0) in subcircuit truth_table_expr
        dot_chain = {
            "title": "点号边界",
            "components": [
                {"id": "U1", "chip": "74HC191", "unit": "A"},
                {"id": "G1A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "GND", "nodes": ["GND", "U1.D_U", "U1.CTEN_N", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "VCC", "nodes": ["VCC", "U1.LOAD_N"]},
                {"name": "U1.Q0", "nodes": ["U1.Q0", "G1A.A"]},
                {"name": "Y", "nodes": ["G1A.Y"]},
            ],
        }
        app._execute_tool("simulate_netlist", {"netlist": dot_chain}, sess)
        sub_dot, _, _ = app._execute_tool(
            "simulate_subcircuit",
            {"scope": ["G1A"], "boundary_inputs": {"U1.Q0": "sweep"}, "assertions": [{"type": "truth_table_expr", "output": "Y", "expr": "~U1.Q0"}]},
            sess,
        )
        self.assertTrue(sub_dot["ok"], sub_dot)
        self.assertEqual(sub_dot["validation_status"], "SPEC_PASS")

        # P1-04 + P2-06 + P2-07: strict types, zero-input typo rejection, chip alias normalization
        alias_nl = {
            "title": "别名计数器",
            "components": [{"id": "U1", "chip": "191", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [],
            "nets": [],
        }
        self.assertTrue(logic_verifier.precheck_spec_assertions(alias_nl, [{"type": "reg_range", "reg": "U1", "min": 0, "max": 15}])["ok"])
        self.assertFalse(logic_verifier.precheck_spec_assertions(alias_nl, [{"type": "self_start", "expected": "false"}])["ok"])
        self.assertFalse(logic_verifier.precheck_spec_assertions(alias_nl, [{"type": "period", "expected": 2.9}])["ok"])
        self.assertFalse(logic_verifier.precheck_spec_assertions(alias_nl, [{"type": "reg_range", "reg": "U1", "min": 0, "max": 4.9}])["ok"])
        self.assertFalse(logic_verifier.precheck_spec_assertions(alias_nl, [{"type": "state_sequence", "expected": ["1"]}])["ok"])

        const_nl = {
            "title": "零输入恒1",
            "components": [{"id": "G1A", "chip": "74HC04", "unit": "A"}],
            "inputs": [],
            "outputs": [{"name": "F", "net": "F"}],
            "nets": [{"name": "GND", "nodes": ["GND", "G1A.A"]}, {"name": "F", "nodes": ["G1A.Y"]}],
        }
        self.assertFalse(logic_verifier.precheck_spec_assertions(const_nl, [{"type": "truth_table_expr", "output": "F", "expr": "1 | TYPO"}])["ok"])

        # P1-05 + P2-08: same-rev re-run without assertions drops SPEC_PASS -> SIM_ONLY; SPEC_FAIL surfaces explicitly; patch auto_sim respects precheck failure
        fa = self._full_adder_netlist()
        app._execute_tool("simulate_netlist", {"netlist": fa, "assertions": [{"type": "truth_table_expr", "output": "S", "expr": "A ^ B ^ Ci"}]}, sess)
        self.assertEqual(app._execute_tool("get_netlist_state", {}, sess)[0]["validation_tier"], "SPEC_PASS")
        app._execute_tool("simulate_netlist", {}, sess)
        self.assertEqual(app._execute_tool("get_netlist_state", {}, sess)[0]["validation_tier"], "SIM_ONLY")
        app._execute_tool("simulate_netlist", {"assertions": [{"type": "truth_table_expr", "output": "S", "expr": "0"}]}, sess)
        self.assertEqual(app._execute_tool("get_netlist_state", {}, sess)[0]["validation_tier"], "SPEC_FAIL")

        # patch_netlist auto_sim with bad assertion must report auto_simulated=False
        sid2 = "ut_r8p_" + uuid.uuid4().hex[:8]
        sess2 = app._get_session(sid2)
        self.addCleanup(app._delete_session, sid2)
        p_res, _, p_meta = app._execute_tool(
            "patch_netlist",
            {
                "title": "单反相器",
                "add_components": [{"id": "G1A", "chip": "74HC04", "unit": "A"}],
                "set_inputs": [{"name": "A", "kind": "signal", "default": 0}],
                "set_outputs": [{"name": "F", "net": "F"}],
                "connect": [{"net": "A", "nodes": ["A", "G1A.A"]}, {"net": "F", "nodes": ["G1A.Y"]}],
                "assertions": [{"type": "truth_table_expr", "output": "NO_SUCH", "expr": "~A"}],
            },
            sess2,
        )
        self.assertTrue(p_res["applied"])
        self.assertFalse(p_res["auto_simulated"])
        self.assertTrue(p_res.get("assertion_precheck_failed"))
        self.assertFalse(p_meta["auto_simulated"])

    def test_interruptible_slow_sse_stream_no_socketio_poisoning(self) -> None:
        """Real Windows loopback TCP SSE test: slow prefill (>0.25s) & slow inter-chunk pause must NOT trigger SocketIO timeout poisoning, while Stop/Interrupt still wake <= 0.25s."""
        import http.server
        import socketserver
        import threading

        mode_box = {"mode": "slow_ok"}

        class _SlowSSEHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                m = mode_box["mode"]
                if m == "hang_prefill":
                    time.sleep(3.0)
                    return
                if m == "slow_ok":
                    # Exceed the 0.25s select poll slice BEFORE sending HTTP headers (simulating Strata prefill)
                    time.sleep(0.6)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()

                def _send_chunk(text: str) -> None:
                    b = text.encode("utf-8")
                    self.wfile.write(f"{len(b):x}\r\n".encode("ascii") + b + b"\r\n")
                    self.wfile.flush()

                _send_chunk('data: {"choices":[{"delta":{"content":"你好"},"finish_reason":null}]}\n\n')
                if m == "hang_midstream":
                    time.sleep(3.0)
                    return
                # Exceed the 0.25s select poll slice BETWEEN SSE chunks
                time.sleep(0.6)
                _send_chunk('data: {"choices":[{"delta":{"content":"世界"},"finish_reason":"stop"}]}\n\n')
                _send_chunk("data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()

        class _ThreadedTCP(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

        srv = _ThreadedTCP(("127.0.0.1", 0), _SlowSSEHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        old_url = app._STRATA_URL
        app._STRATA_URL = f"http://127.0.0.1:{port}"
        try:
            # 1. Slow prefill (0.6s) + slow inter-chunk gap (0.6s) -> MUST succeed with zero SocketIO poisoning
            mode_box["mode"] = "slow_ok"
            res = app._stream_strata_completion(
                [{"role": "user", "content": "hi"}],
                "low",
                lambda _e, _d: None,
                use_tools=False,
            )
            self.assertEqual(res["content"], "你好世界")
            self.assertTrue(res["saw_done"])

            # 2. Cancel during prefill (before headers arrive) -> wakes in < 1.0s
            mode_box["mode"] = "hang_prefill"
            cancel_ev = threading.Event()
            threading.Timer(0.15, cancel_ev.set).start()
            t0 = time.monotonic()
            with self.assertRaises(app.RunCancelledError):
                app._stream_strata_completion(
                    [{"role": "user", "content": "hi"}],
                    "low",
                    lambda _e, _d: None,
                    use_tools=False,
                    cancel_event=cancel_ev,
                )
            self.assertLess(time.monotonic() - t0, 1.2)

            # 3. Interrupt mid-stream (between chunks) -> wakes in < 1.0s
            mode_box["mode"] = "hang_midstream"
            int_ev = threading.Event()
            threading.Timer(0.15, int_ev.set).start()
            t1 = time.monotonic()
            with self.assertRaises(app.GenerationInterruptedError):
                app._stream_strata_completion(
                    [{"role": "user", "content": "hi"}],
                    "low",
                    lambda _e, _d: None,
                    use_tools=False,
                    interrupt_event=int_ev,
                )
            self.assertLess(time.monotonic() - t1, 1.2)
        finally:
            app._STRATA_URL = old_url
            srv.shutdown()
            srv.server_close()

    def test_thinking_repetition_guard_and_truth_table_maxterms(self) -> None:
        """ThinkingRepetitionGuard must abort hmm-loop & jittery filler collapse fast without false positives on logic analysis; verify_truth_table must expose maxterms/zero_inputs."""
        import logic_verifier

        # 1. Verbatim Round-56 hmm-loop caught fast on reasoning_content stream
        g1 = app.ThinkingRepetitionGuard()
        hmm_stream = (
            "OK, I disconnected DEC2A.C from INV_Q1_HOUR. Now DEC2A.C is floating. "
            "I need to connect it to U3.Q1 directly (for decode 11=1011, Q1=1). "
            "Hmm, but wait, actually, hmm, let me reconsider. Hmm, actually, "
            + ("hmm, " * 60)
        )
        with self.assertRaises(app.GenerationLoopDetected) as ctx1:
            for i in range(0, len(hmm_stream), 12):
                g1.feed(hmm_stream[i:i + 12])
        self.assertEqual(ctx1.exception.channel, "thinking")

        # 2. Jittery non-periodic filler collapse ("hmm, wait, actually, hmm, wait...")
        g2 = app.ThinkingRepetitionGuard()
        jitter = (
            "Let me double check the counter wiring. "
            + " ".join(["hmm,", "wait,", "hmm,", "actually,", "hmm,", "wait,", "hmm,", "hmm,"] * 12)
        )
        with self.assertRaises(app.GenerationLoopDetected) as ctx2:
            g2.feed(jitter, flush=True)
        self.assertEqual(ctx2.exception.channel, "thinking")

        # 3. Legitimate digital-logic boolean & pin analysis must NOT false-trigger
        g3 = app.ThinkingRepetitionGuard()
        legit = "\n".join(
            f"State {s:04b}: Q3={(s>>3)&1}, Q2={(s>>2)&1}, Q1={(s>>1)&1}, Q0={s&1} -> "
            f"NAND(Q3, NOT(Q2), Q1, Q0) = {0 if s == 11 else 1}; check U1.Q0 -> U4.A and U2.Q1 -> U5.B."
            for s in range(16)
        )
        g3.feed(legit, flush=True)

        # 3b. Dense pin-mapping prose with repeated prepositions ("to") & parallel U1/U2/U3/U4 chip blocks must NOT false-trigger!
        g3b = app.ThinkingRepetitionGuard()
        pin_plan = (
            "Connect U1.Q0 to U5.A, U1.Q1 to U5.B, U1.Q2 to U5.C, U1.Q3 to U5.D, "
            "U2.Q0 to U6.A, U2.Q1 to U6.B, U2.Q2 to U6.C, U2.Q3 to U6.D, "
            "U3.Q0 to U7.A, U3.Q1 to U7.B, U3.Q2 to U7.C, U3.Q3 to U7.D, "
            "U4.Q0 to U8.A, U4.Q1 to U8.B, U4.Q2 to U8.C, U4.Q3 to U8.D, "
            "U5.a to SEG1.a, U5.b to SEG1.b, U5.c to SEG1.c, U5.d to SEG1.d, U5.e to SEG1.e, U5.f to SEG1.f, U5.g to SEG1.g.\n"
        )
        g3b.feed(pin_plan, flush=True)

        g3c = app.ThinkingRepetitionGuard()
        parallel_chips = "\n".join(
            f"Counter stage U{i} (74HC191): tie D0/D1/D2/D3 to GND, tie D_U to GND for up-counting, "
            f"connect CLK to main clock net CLK, connect U{i}.Q0..U{i}.Q3 to decoder U{i+4}.A..U{i+4}.D, "
            f"and wire U{i}.LOAD_N to feedback net STAGE{i}_LOAD_N with active-low decode logic."
            for i in range(1, 5)
        )
        g3c.feed(parallel_chips, flush=True)

        # 3c. _sanitize_messages_for_llm must strip kind='system_pause' so LLM never imitates pause banners!
        san_after_tool = app._sanitize_messages_for_llm([
            {"role": "user", "content": "设计计数器"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "lookup_chip", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "lookup_chip", "content": '{"ok":true}'},
            {"role": "assistant", "content": "【运行已暂停 · loop_aborted】\n第 2 轮连续触发思考流复读熔断", "kind": "system_pause"},
            {"role": "user", "content": "继续"},
        ])
        self.assertEqual([m["role"] for m in san_after_tool], ["user", "assistant", "tool", "user"])
        self.assertFalse(any("【运行已暂停" in str(m.get("content") or "") for m in san_after_tool))

        san_between_users = app._sanitize_messages_for_llm([
            {"role": "user", "content": "设计计数器"},
            {"role": "assistant", "content": "【运行已暂停 · loop_aborted】", "kind": "system_pause"},
            {"role": "user", "content": "继续"},
        ])
        self.assertEqual([m["role"] for m in san_between_users], ["user"])
        self.assertIn("设计计数器", san_between_users[0]["content"])
        self.assertIn("继续", san_between_users[0]["content"])

        # 4. End-to-end _stream_strata_completion aborts reasoning_content loop and carries channel='thinking'
        class _FakeThinkingLoopResp:
            def __init__(self) -> None:
                self._lines = [
                    b'data: {"choices":[{"delta":{"reasoning_content":"Checking U3. "},"finish_reason":null}]}\n',
                    *[
                        b'data: {"choices":[{"delta":{"reasoning_content":"hmm, hmm, hmm, hmm, "},"finish_reason":null}]}\n'
                        for _ in range(20)
                    ],
                    b'data: {"choices":[{"delta":{"content":"done"},"finish_reason":"stop"}]}\n',
                    b"data: [DONE]\n",
                ]
                self.closed = False

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.closed = True

            def __iter__(self):
                return iter(self._lines)

        fake_resp = _FakeThinkingLoopResp()
        with patch.object(app.NO_PROXY_OPENER, "open", return_value=fake_resp):
            with self.assertRaises(app.GenerationLoopDetected) as ctx3:
                app._stream_strata_completion(
                    [{"role": "user", "content": "hi"}],
                    "low",
                    lambda _e, _d: None,
                    use_tools=False,
                    anti_loop_sampling=True,
                )
        self.assertEqual(ctx3.exception.channel, "thinking")
        self.assertTrue(fake_resp.closed)

        # 5. verify_logic(mode="truth_table") exposes maxterms & zero_inputs for active-low decoders
        tt = logic_verifier.build_truth_table(
            {"DEC2A_Y": "NAND(Q3, Q2, NOT(Q1), Q0)", "DEC11_Y": "NAND(Q3, NOT(Q2), Q1, Q0)"},
            inputs=["Q3", "Q2", "Q1", "Q0"],
        )
        self.assertEqual(tt["maxterms"]["DEC2A_Y"], [13])
        self.assertEqual(tt["zero_inputs"]["DEC2A_Y"], ["1101(13)"])
        self.assertEqual(tt["maxterms"]["DEC11_Y"], [11])
        self.assertEqual(tt["zero_inputs"]["DEC11_Y"], ["1011(11)"])

    def test_transient_async_pulse_clock_and_input_diagnostics(self) -> None:
        """Simulator must emit TRANSIENT_ASYNC_PULSE_CLOCK / TRANSIENT_ASYNC_PULSE_INPUT when a self-clearing async pulse drives a downstream CLK or sampled input, and never false-positive on clean Q-bit ripple."""
        # 1. U1 (74HC191 mod-6 async LOAD_N at 6=0110) directly drives U2.CLK -> TRANSIENT_ASYNC_PULSE_CLOCK
        #    and INV(LOAD_U1) drives FF.D (74HC74) -> TRANSIENT_ASYNC_PULSE_INPUT
        nl_bad = {
            "title": "同拍异步脉冲级联反例",
            "components": [
                {"id": "U1", "chip": "74HC191", "unit": "A"},
                {"id": "U2", "chip": "74HC191", "unit": "A"},
                {"id": "FF1", "chip": "74HC74", "unit": "A"},
                {"id": "G1A", "chip": "74HC00", "unit": "A"},
                {"id": "I1A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": "U2Q0", "net": "U2Q0"}, {"name": "FFQ", "net": "FFQ"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK", "FF1.CLK"]},
                {"name": "GND", "nodes": ["GND", "U1.D_U", "U1.CTEN_N", "U1.D0", "U1.D1", "U1.D2", "U1.D3",
                                          "U2.D_U", "U2.CTEN_N", "U2.D0", "U2.D1", "U2.D2", "U2.D3"]},
                {"name": "VCC", "nodes": ["VCC", "U2.LOAD_N", "FF1.PRE_N", "FF1.CLR_N"]},
                {"name": "Q1", "nodes": ["U1.Q1", "G1A.A"]},
                {"name": "Q2", "nodes": ["U1.Q2", "G1A.B"]},
                {"name": "LOAD_U1", "nodes": ["G1A.Y", "U1.LOAD_N", "U2.CLK", "I1A.A"]},
                {"name": "PULSE_HI", "nodes": ["I1A.Y", "FF1.D"]},
                {"name": "U2Q0", "nodes": ["U2.Q0"]},
                {"name": "FFQ", "nodes": ["FF1.Q"]},
            ],
        }
        sim_bad = simulator.simulate_netlist(nl_bad, mode="sequential", cycles=16, reset_cycles=1)
        findings = (sim_bad.get("event_diagnostics") or {}).get("causal_findings") or []
        by_code = {f.get("code"): f for f in findings if f.get("code")}
        self.assertIn("TRANSIENT_ASYNC_PULSE_CLOCK", by_code, findings)
        self.assertEqual(by_code["TRANSIENT_ASYNC_PULSE_CLOCK"]["component"], "U2")
        self.assertIn("LOAD_U1", by_code["TRANSIENT_ASYNC_PULSE_CLOCK"]["fact"])
        self.assertIn("TRANSIENT_ASYNC_PULSE_INPUT", by_code, findings)
        self.assertEqual(by_code["TRANSIENT_ASYNC_PULSE_INPUT"]["component"], "FF1")
        self.assertIn("FF1.D", by_code["TRANSIENT_ASYNC_PULSE_INPUT"]["fact"])

        # 2. Clean Q-bit ripple (!U1.Q2 drives U2.CLK): U2 toggles cleanly and ZERO TRANSIENT_ASYNC_PULSE_* findings
        nl_good = {
            "title": "全拍Q位级联正例",
            "components": [
                {"id": "U1", "chip": "74HC191", "unit": "A"},
                {"id": "U2", "chip": "74HC191", "unit": "A"},
                {"id": "G1A", "chip": "74HC00", "unit": "A"},
                {"id": "I1A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": "U2Q0", "net": "U2Q0"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "GND", "nodes": ["GND", "U1.D_U", "U1.CTEN_N", "U1.D0", "U1.D1", "U1.D2", "U1.D3",
                                          "U2.D_U", "U2.CTEN_N", "U2.D0", "U2.D1", "U2.D2", "U2.D3"]},
                {"name": "VCC", "nodes": ["VCC", "U2.LOAD_N"]},
                {"name": "Q1", "nodes": ["U1.Q1", "G1A.A"]},
                {"name": "Q2", "nodes": ["U1.Q2", "G1A.B", "I1A.A"]},
                {"name": "LOAD_U1", "nodes": ["G1A.Y", "U1.LOAD_N"]},
                {"name": "U2_CLK", "nodes": ["I1A.Y", "U2.CLK"]},
                {"name": "U2Q0", "nodes": ["U2.Q0"]},
            ],
        }
        sim_good = simulator.simulate_netlist(nl_good, mode="sequential", cycles=16, reset_cycles=1)
        regs_good = (sim_good.get("event_diagnostics") or {}).get("registers") or {}
        self.assertGreater(regs_good["U2"]["state_changes"], 0)
        codes_good = {f.get("code") for f in ((sim_good.get("event_diagnostics") or {}).get("causal_findings") or [])}
        self.assertNotIn("TRANSIENT_ASYNC_PULSE_CLOCK", codes_good)
        self.assertNotIn("TRANSIENT_ASYNC_PULSE_INPUT", codes_good)


class TestEDASafetySynthAndWatchdog(unittest.TestCase):
    """Comprehensive tests for Edge watchdog anti-false-kill, P0 transactional safety, P1 predicate/DAG verifier, P2 synthesize_comb, and P3 resource panel."""

    def test_p0_transactional_safety_move_pins_drive_and_dirty_semantics(self) -> None:
        sid = "ut_p0_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)

        p0, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1", "chip": "74HC191", "unit": "A"},
                    {"id": "U2", "chip": "74HC191", "unit": "A"},
                    {"id": "U4A", "chip": "74HC00", "unit": "A"},
                    {"id": "U4B", "chip": "74HC00", "unit": "B"},
                ],
                "add_inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
                "tie_pins": {"GND": ["U4A.A", "U4B.A"]},
                "validate": "erc",
            },
            sess,
        )
        self.assertTrue(p0["ok"], p0)
        rev0 = p0["netlist_rev"]

        # 1. Cross-component push-pull output short (U1.Q3 + U2.Q2 in MIN59) -> REJECTED atomically!
        p_short, _, _ = app._execute_tool(
            "patch_netlist",
            {"connect": [{"net": "MIN59", "nodes": ["U1.Q3", "U2.Q2"]}]},
            sess,
        )
        self.assertFalse(p_short["ok"])
        self.assertIn("DRIVER_CONFLICT", p_short["error"])
        self.assertEqual(sess["netlist_rev"], rev0)

        # 2. tie_pins on output pin -> REJECTED atomically!
        p_rail, _, _ = app._execute_tool(
            "patch_netlist",
            {"tie_pins": {"GND": ["U1.Q3"]}},
            sess,
        )
        self.assertFalse(p_rail["ok"])
        self.assertIn("OUTPUT_RAIL_SHORT", p_rail["error"])
        self.assertEqual(sess["netlist_rev"], rev0)

        # 3. drive/fanout from input-only pin or into totem output -> REJECTED atomically!
        p_dir1, _, _ = app._execute_tool(
            "patch_netlist",
            {"drive": [{"source": "U4A.A", "targets": ["U4B.B"]}]},
            sess,
        )
        self.assertFalse(p_dir1["ok"])
        self.assertIn("INVALID_DRIVE_DIRECTION", p_dir1["error"])

        p_dir2, _, _ = app._execute_tool(
            "patch_netlist",
            {"drive": [{"source": "U1.Q3", "targets": ["U2.Q2"]}]},
            sess,
        )
        self.assertFalse(p_dir2["ok"])
        self.assertIn("INVALID_DRIVE_DIRECTION", p_dir2["error"])

        # 4. move_pins with wrong `from` fails PRECONDITION_FAILED; matching `from` moves cleanly!
        p_pre, _, _ = app._execute_tool(
            "patch_netlist",
            {"move_pins": [{"pin": "U4A.A", "from": "VCC", "to": "SIG_X"}]},
            sess,
        )
        self.assertFalse(p_pre["ok"])
        self.assertIn("PRECONDITION_FAILED", p_pre["error"])

        p_mv, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "move_pins": [{"pin": "U4A.A", "from": "GND", "to": "U1_Q3"}],
                "drive": [{"source": "U1.Q3", "targets": ["U4B.A"], "net": "U1_Q3", "move_targets": True}],
                "validate": "erc",
            },
            sess,
        )
        self.assertTrue(p_mv["ok"], p_mv)
        self.assertEqual(p_mv["erc"]["conflict_count"], 0)
        self.assertEqual(p_mv["patch_changed"].get("moved_pins"), 1)

        # 5. summarize_netlist_semantics marks corrupted bridged netlist as semantics_unreliable
        dirty_nl = {
            "title": "dirty",
            "components": [
                {"id": "U1", "chip": "74HC191", "unit": "A"},
                {"id": "U2", "chip": "74HC191", "unit": "A"},
                {"id": "U4A", "chip": "74HC00", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [],
            "nets": [
                {"name": "GND", "nodes": ["GND", "U4A.A", "U1.D3"]},
                {"name": "MIN59", "nodes": ["U1.Q3", "U2.Q2", "U4A.A"]},
            ],
        }
        sem_dirty = simulator.summarize_netlist_semantics(dirty_nl)
        self.assertTrue(sem_dirty.get("semantics_unreliable"))
        self.assertTrue(sem_dirty.get("root_conflicts"))

    def test_p1_constants_dag_composition_and_check_predicate(self) -> None:
        import logic_verifier

        # 1. VCC/GND/HIGH/LOW constants + DAG named-expression composition (exact s_j6ez65yj R60-R64 bug!)
        tt = logic_verifier.build_truth_table(
            {"C59": "NAND(TQ2, UQ3)", "ENT": "NAND(C59, VCC)"},
            inputs=["TQ2", "UQ3"],
        )
        self.assertEqual(tt["inputs"], ["TQ2", "UQ3"])
        self.assertEqual(tt["row_count"], 4)
        self.assertEqual(tt["composed_expressions"], ["C59"])
        # C59 = !(TQ2 & UQ3), ENT = !(C59 & 1) = !C59 = TQ2 & UQ3 -> minterms=[3]
        self.assertEqual(tt["minterms"]["C59"], [0, 1, 2])
        self.assertEqual(tt["minterms"]["ENT"], [3])

        # Cyclic named expressions must raise ExprError
        with self.assertRaises(logic_verifier.ExprError):
            logic_verifier.build_truth_table({"A": "~B", "B": "~A"})

        # 2. Specification-driven check_predicate catches NAND(Q3, Q2) != eq(10) immediately with counterexample 10 (1010)
        bad_p = logic_verifier.run_verify_logic({
            "mode": "check_predicate",
            "bus": ["Q3", "Q2", "Q1", "Q0"],
            "expected": {"op": "eq", "value": 10},
            "active_level": 0,
            "candidate": "NAND(Q3, Q2)",
            "domain": {"min": 0, "max": 10},
        })
        self.assertFalse(bad_p["equivalent"])
        self.assertEqual(bad_p["first_counterexample"]["decimal"], 10)
        self.assertEqual(bad_p["first_counterexample"]["binary"], "1010")
        self.assertEqual(bad_p["first_counterexample"]["expected"], 0)
        self.assertEqual(bad_p["first_counterexample"]["actual"], 1)

        # Partial decode NAND(Q3, Q1) over domain 0..10 IS equivalent in domain AND transparently lists outside-domain triggers!
        dom_ok = logic_verifier.run_verify_logic({
            "mode": "check_predicate",
            "bus": ["Q3", "Q2", "Q1", "Q0"],
            "expected": {"op": "eq", "value": 10},
            "active_level": 0,
            "candidate": "NAND(Q3, Q1)",
            "domain": {"min": 0, "max": 10},
        })
        self.assertTrue(dom_ok["equivalent"])
        self.assertIn("1011(11)", dom_ok.get("asserted_states_outside_domain") or [])

        # Exact decode over full 0..15 domain
        exact_ok = logic_verifier.run_verify_logic({
            "mode": "check_predicate",
            "bus": ["Q3", "Q2", "Q1", "Q0"],
            "expected": {"op": "eq", "value": 10},
            "active_level": 0,
            "candidate": "NAND(Q3, ~Q2, Q1, ~Q0)",
        })
        self.assertTrue(exact_ok["equivalent"])
        self.assertEqual(exact_ok["mismatch_count"], 0)

    def test_p2_p3_synthesize_comb_inventory_reuse_unsat_and_resources_panel(self) -> None:
        sid = "ut_p2_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        # Restrict to user's real kit gate profile: 74HC08/10/32 = 0; 74HC00=2, 74HC04=2, 74HC20=4, 74HC86=1
        sess["inventory_overrides"] = {
            "74HC08": 0, "74HC10": 0, "74HC32": 0,
            "74HC00": 2, "74HC04": 2, "74HC20": 4, "74HC86": 1,
        }

        # 1. Build a 74HC191 counter and synthesize active-low decode eq(10) onto available 74HC20+74HC04!
        app._execute_tool(
            "patch_netlist",
            {
                "add_components": [{"id": "U1", "chip": "74HC191", "unit": "A"}],
                "add_inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
                "connect": [{"net": "CLK", "nodes": ["CLK", "U1.CLK"]}],
                "tie_pins": {"GND": ["U1.D_U", "U1.CTEN_N", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                "validate": "erc",
            },
            sess,
        )
        syn1, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U1.Q3", "Q2": "U1.Q2", "Q1": "U1.Q1", "Q0": "U1.Q0"},
                "outputs": [
                    {
                        "net": "DEC_MOD10_N",
                        "bus": ["Q3", "Q2", "Q1", "Q0"],
                        "predicate": {"op": "eq", "value": 10},
                        "active_level": 0,
                        "targets": ["U1.LOAD_N"],
                    }
                ],
                "validate": "erc",
            },
            sess,
        )
        self.assertTrue(syn1["ok"], syn1)
        self.assertTrue(syn1["synthesized"]["equivalent"])
        self.assertEqual(syn1["synthesized"]["verified_cases"], 16)
        # Auto-sim should run immediately since ERC is now PASS and U1 should count mod-10 (0..9)!
        self.assertEqual((syn1.get("cycle_info") or {}).get("period"), 10)
        # P3 resources panel exposes free units inside placed packages!
        st = app._execute_tool("get_netlist_state", {}, sess)[0]
        self.assertIn("resources", st)
        self.assertTrue(st["resources"]["free_units_in_placed_packages"])
        banner = app._format_draft_checkpoint_banner(
            sess["draft_netlist"],
            sess["artifacts"],
            netlist_rev=sess["netlist_rev"],
            inventory_limits=app._effective_session_inventory(sess),
        )
        self.assertIn("已置封装空闲单元", banner)

        # 2. Full adder synthesis using 74HC86 XOR + NAND-NAND carry (different circuit family!)
        sid_fa = "ut_fa_" + uuid.uuid4().hex[:8]
        sess_fa = app._get_session(sid_fa)
        self.addCleanup(app._delete_session, sid_fa)
        sess_fa["inventory_overrides"] = {"74HC08": 0, "74HC32": 0, "74HC00": 2, "74HC04": 2, "74HC20": 2, "74HC86": 1}
        app._execute_tool(
            "patch_netlist",
            {
                "add_inputs": [
                    {"name": "A", "kind": "signal", "default": 0},
                    {"name": "B", "kind": "signal", "default": 0},
                    {"name": "Ci", "kind": "signal", "default": 0},
                ],
                "set_outputs": [{"name": "S", "net": "S"}, {"name": "Co", "net": "Co"}],
                "validate": "none",
            },
            sess_fa,
        )
        syn_fa, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"A": "A", "B": "B", "Ci": "Ci"},
                "outputs": [
                    {"net": "S", "expr": "A ^ B ^ Ci"},
                    {"net": "Co", "expr": "(A & B) | (Ci & (A ^ B))"},
                ],
                "validate": "erc",
            },
            sess_fa,
        )
        self.assertTrue(syn_fa["ok"], syn_fa)
        self.assertTrue(syn_fa["synthesized"]["equivalent"])
        self.assertTrue(any("74HC86" in g for g in syn_fa["synthesized"]["added_gates"]))

        # 3. Strict inventory UNSAT when all gate chips have limit 0
        sid_u = "ut_unsat_" + uuid.uuid4().hex[:8]
        sess_u = app._get_session(sid_u)
        self.addCleanup(app._delete_session, sid_u)
        sess_u["inventory_overrides"] = {
            "74HC00": 0, "74HC04": 0, "74HC08": 0, "74HC10": 0, "74HC20": 0, "74HC32": 0, "74HC86": 0,
        }
        app._execute_tool(
            "patch_netlist",
            {"add_inputs": [{"name": "A", "kind": "signal", "default": 0}, {"name": "B", "kind": "signal", "default": 0}], "validate": "none"},
            sess_u,
        )
        syn_u, _, _ = app._execute_tool(
            "synthesize_comb",
            {"input_map": {"A": "A", "B": "B"}, "outputs": [{"net": "Y", "expr": "A & B"}]},
            sess_u,
        )
        self.assertFalse(syn_u["ok"])
        self.assertEqual(syn_u["code"], "MAPPING_NOT_FOUND")
        self.assertEqual(syn_u.get("proof_status"), "NOT_PROVEN")
        self.assertFalse(syn_u.get("search_complete"))
        self.assertTrue(isinstance(syn_u.get("unsupported_available_devices"), list))

    def test_edge_background_tab_watchdog_does_not_kill_after_run(self) -> None:
        """Tabs must NOT be expired while active_runs > 0, and finishing a run grants a fresh grace window while explicit /api/bye still shuts down promptly."""
        import copy
        srv = app.ThreadingHTTPServer(("127.0.0.1", 0), app.AgentHTTPHandler)
        t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
        t_srv.start()
        old_state = copy.deepcopy({k: v for k, v in app._CLIENT_STATE.items() if k != "server_ref"})
        try:
            now_m = time.monotonic()
            with app._CLIENT_LOCK:
                app._CLIENT_STATE["tabs"] = {"edge_bg_tab": now_m - 100.0}  # stale timestamp during background run
                app._CLIENT_STATE["ever_connected"] = True
                app._CLIENT_STATE["active_runs"] = 1
                app._CLIENT_STATE["active_streams"] = 0
                app._CLIENT_STATE["activate_until"] = 0.0
                app._CLIENT_STATE["last_zero_at"] = None
                app._CLIENT_STATE["lifecycle"] = "running"
            # Even with a tiny idle_grace_s=2.0, active_runs=1 refreshes tab timestamp and prevents expiration!
            t_watch = app._start_auto_shutdown_watchdog(srv, idle_grace_s=2.0, bye_grace_s=1.0)
            time.sleep(1.4)
            with app._CLIENT_LOCK:
                self.assertIn("edge_bg_tab", app._CLIENT_STATE["tabs"])
                self.assertEqual(app._CLIENT_STATE["lifecycle"], "running")
            self.assertTrue(t_srv.is_alive())
        finally:
            with app._CLIENT_LOCK:
                app._CLIENT_STATE["lifecycle"] = "stopped"
            if "t_watch" in locals() and t_watch is not None:
                t_watch.join(2.5)
            srv.shutdown()
            srv.server_close()
            t_srv.join(2.0)
            with app._CLIENT_LOCK:
                app._CLIENT_STATE.update(old_state)

    def test_astra_round9_p0_p1_p2_hardening(self) -> None:
        """Regression suite covering all 8 findings (1 P0, 5 P1, 2 P2) from Astra Round-9 cross-review."""
        import copy
        import logic_verifier
        import comb_synth

        # P0-1: Conflict substitution via set_nets ([U1A.Y, U1B.Y] -> [U1A.Y, U1C.Y]) must be rejected!
        sid_p0 = "ut_r9_p0_" + uuid.uuid4().hex[:8]
        sess_p0 = app._get_session(sid_p0)
        self.addCleanup(app._delete_session, sid_p0)
        sess_p0["draft_netlist"] = {
            "title": "legacy_conflict",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "U1B", "chip": "74HC04", "unit": "B"},
                {"id": "U1C", "chip": "74HC04", "unit": "C"},
            ],
            "inputs": [{"name": "A", "kind": "signal", "default": 0}],
            "outputs": [{"name": "Y", "net": "SHORT"}],
            "nets": [
                {"name": "A", "nodes": ["A", "U1A.A", "U1B.A", "U1C.A"]},
                {"name": "SHORT", "nodes": ["U1A.Y", "U1B.Y"]},
            ],
        }
        sess_p0["netlist_rev"] = 1
        p_sub, _, _ = app._execute_tool(
            "patch_netlist",
            {"set_nets": [{"name": "SHORT", "nodes": ["U1A.Y", "U1C.Y"]}]},
            sess_p0,
        )
        self.assertFalse(p_sub["ok"], p_sub)
        self.assertIn(p_sub.get("code"), ("DRIVER_CONFLICT", "ELECTRICAL_CONFLICT_REJECTED"))
        self.assertEqual(sess_p0["netlist_rev"], 1)

        # P1-1: Direct VCC+GND short in a net must set semantics_unreliable=True and populate root_conflicts
        nl_rail_short = {
            "title": "rail_short",
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "inputs": [],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "X", "nodes": ["VCC", "GND", "U1A.A"]},
                {"name": "Y", "nodes": ["U1A.Y"]},
            ],
        }
        sem_rs = simulator.summarize_netlist_semantics(nl_rail_short)
        self.assertTrue(sem_rs.get("semantics_unreliable"), sem_rs)
        self.assertTrue(sem_rs.get("root_conflicts"), sem_rs)

        # P1-2: synthesize_comb duplicate target pin across outputs rejected with DUPLICATE_SYNTH_TARGET
        sid_dup = "ut_r9_dup_" + uuid.uuid4().hex[:8]
        sess_dup = app._get_session(sid_dup)
        self.addCleanup(app._delete_session, sid_dup)
        app._execute_tool(
            "patch_netlist",
            {
                "add_components": [{"id": "U1", "chip": "74HC191", "unit": "A"}],
                "add_inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
                "connect": [{"net": "CLK", "nodes": ["CLK", "U1.CLK"]}],
                "tie_pins": {"GND": ["U1.D_U", "U1.CTEN_N", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                "validate": "none",
            },
            sess_dup,
        )
        syn_dup, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q0": "U1.Q0", "Q1": "U1.Q1"},
                "outputs": [
                    {"net": "OUT1", "expr": "~Q0", "targets": ["U1.LOAD_N"], "move_targets": True},
                    {"net": "OUT2", "expr": "~Q1", "targets": ["U1.LOAD_N"], "move_targets": True},
                ],
                "validate": "erc",
            },
            sess_dup,
        )
        self.assertFalse(syn_dup["ok"], syn_dup)
        self.assertEqual(syn_dup.get("code"), "DUPLICATE_SYNTH_TARGET")

        # P1-3: Collision-free fallback net naming when both U1_Q0 and SIG_U1_Q0 already exist!
        sid_col = "ut_r9_col_" + uuid.uuid4().hex[:8]
        sess_col = app._get_session(sid_col)
        self.addCleanup(app._delete_session, sid_col)
        app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1", "chip": "74HC191", "unit": "A"},
                    {"id": "U2A", "chip": "74HC04", "unit": "A"},
                    {"id": "U2B", "chip": "74HC04", "unit": "B"},
                ],
                "add_inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
                "connect": [
                    {"net": "CLK", "nodes": ["CLK", "U1.CLK"]},
                    {"net": "U1_Q0", "nodes": ["U2A.Y"]},
                    {"net": "SIG_U1_Q0", "nodes": ["U2B.Y"]},
                ],
                "tie_pins": {"GND": ["U1.D_U", "U1.CTEN_N", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2A.A", "U2B.A"]},
                "validate": "none",
            },
            sess_col,
        )
        syn_col, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q0": "U1.Q0"},
                "outputs": [{"net": "INV_Q0", "expr": "~Q0", "targets": ["U1.LOAD_N"]}],
                "validate": "erc",
            },
            sess_col,
        )
        self.assertTrue(syn_col["ok"], syn_col)
        nets_by_name = {n["name"]: n["nodes"] for n in sess_col["draft_netlist"]["nets"]}
        self.assertEqual(nets_by_name["U1_Q0"], ["U2A.Y"])
        self.assertEqual(nets_by_name["SIG_U1_Q0"], ["U2B.Y"])
        self.assertIn("SIG_U1_Q0_1", nets_by_name)
        self.assertIn("U1.Q0", nets_by_name["SIG_U1_Q0_1"])

        # P1-4: Case-insensitive duplicate output names in build_truth_table raise ExprError (no cycle bypass)
        with self.assertRaises(logic_verifier.ExprError):
            logic_verifier.build_truth_table({"X": "X", "x": "A"})

        # P1-5: Reserved constants cannot be shadowed by declared inputs or output names
        with self.assertRaises(logic_verifier.ExprError):
            logic_verifier.build_truth_table({"HIGH": "A", "Z": "HIGH"})
        with self.assertRaises(logic_verifier.ExprError):
            logic_verifier.check_predicate(["HIGH", "A"], {"op": "eq", "value": 1}, "A")

        # P2-1: Package grouping in resource summary matches simulator.check_inventory() for NANDA/NANDB
        nl_pkg = {
            "title": "pkg_match",
            "components": [
                {"id": "NANDA", "chip": "74HC00", "unit": "A"},
                {"id": "NANDB", "chip": "74HC00", "unit": "B"},
            ],
            "inputs": [{"name": "A", "kind": "signal", "default": 0}],
            "outputs": [],
            "nets": [{"name": "A", "nodes": ["A", "NANDA.A", "NANDA.B", "NANDB.A", "NANDB.B"]}],
        }
        inv_res = simulator.check_inventory(nl_pkg, {"74HC00": 2})
        self.assertEqual(inv_res["usage"]["74HC00"]["count"], 2)
        res_panel = app._build_resource_summary(nl_pkg, {"74HC00": 2})
        self.assertEqual(res_panel["remaining_ic_packages"].get("74HC00"), 0, res_panel)

        # P2-2: /api/heartbeat must NOT erase post_run_grace_until; explicit last-tab /api/bye DOES clear it
        port_hb = _find_free_port()
        srv_hb = app.ThreadingHTTPServer(("127.0.0.1", port_hb), app.AgentHTTPHandler)
        t_hb = threading.Thread(target=srv_hb.serve_forever, daemon=True)
        t_hb.start()
        old_state = copy.deepcopy({k: v for k, v in app._CLIENT_STATE.items() if k != "server_ref"})
        try:
            future_grace = time.monotonic() + 120.0
            with app._CLIENT_LOCK:
                app._CLIENT_STATE["tabs"] = {}
                app._CLIENT_STATE["activate_until"] = time.monotonic() + 30.0
                app._CLIENT_STATE["post_run_grace_until"] = future_grace
                app._CLIENT_STATE["lifecycle"] = "running"
            base_hb = f"http://127.0.0.1:{port_hb}"
            st1, _ = _http_json(f"{base_hb}/api/heartbeat", method="POST", payload={"tab_id": "t_keep"})
            self.assertEqual(st1, 200)
            with app._CLIENT_LOCK:
                self.assertEqual(app._CLIENT_STATE["activate_until"], 0.0)
                self.assertEqual(app._CLIENT_STATE["post_run_grace_until"], future_grace)
            st2, _ = _http_json(f"{base_hb}/api/bye", method="POST", payload={"tab_id": "t_keep"})
            self.assertEqual(st2, 200)
            with app._CLIENT_LOCK:
                self.assertEqual(app._CLIENT_STATE["post_run_grace_until"], 0.0)
        finally:
            srv_hb.shutdown()
            srv_hb.server_close()
            t_hb.join(2.0)
            with app._CLIENT_LOCK:
                app._CLIENT_STATE.update(old_state)


class TestRound10DiagnosticsTransactionsAndVerification(unittest.TestCase):
    """Comprehensive Round-10 tests covering P0-1..P0-4, P1-1..P1-3, and P2-1..P2-2 across diverse circuits."""

    def test_p0_1_p0_2_transactional_patch_and_oscillation_gate(self) -> None:
        sid = "ut_r10_p0_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)

        # Build two inverters + one 2-input NAND
        p0, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "G1A", "chip": "74HC04", "unit": "A"},
                    {"id": "G1B", "chip": "74HC04", "unit": "B"},
                    {"id": "G2A", "chip": "74HC00", "unit": "A"},
                ],
                "add_inputs": [{"name": "A", "kind": "signal", "default": 0}, {"name": "B", "kind": "signal", "default": 0}],
                "connect": [
                    {"net": "OLD_NET_1", "nodes": ["A", "G1A.A"]},
                    {"net": "OLD_NET_2", "nodes": ["B", "G1B.A"]},
                    {"net": "G1A_Y", "nodes": ["G1A.Y", "G2A.A"]},
                    {"net": "G1B_Y", "nodes": ["G1B.Y", "G2A.B"]},
                ],
                "validate": "erc",
            },
            sess,
        )
        self.assertTrue(p0["ok"], p0)
        rev0 = sess["netlist_rev"]

        # 1. Exact #044 pattern: move_pins OUT of a net that is ALSO deleted in remove_nets -> MUST SUCCEED!
        p_mv_del, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "move_pins": [{"pin": "G2A.A", "from": "G1A_Y", "to": "OLD_NET_1"}],
                "remove_nets": ["G1A_Y"],
                "validate": "erc",
            },
            sess,
        )
        self.assertTrue(p_mv_del["ok"], p_mv_del)
        self.assertEqual(p_mv_del["patch_changed"].get("moved_pins"), 1)

        # 2. Moving a pin INTO a net also listed in remove_nets -> MUST REJECT (REMOVE_TARGET_NET_CONFLICT)!
        p_bad_del, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "move_pins": [{"pin": "G2A.A", "from": "OLD_NET_1", "to": "OLD_NET_2"}],
                "remove_nets": ["OLD_NET_2"],
            },
            sess,
        )
        self.assertFalse(p_bad_del["ok"])
        self.assertIn("REMOVE_TARGET_NET_CONFLICT", p_bad_del["error"])

        # 3. Conflicting target moves for the same pin -> MUST REJECT (CONFLICTING_PIN_MOVE)!
        p_conf_mv, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "move_pins": [
                    {"pin": "G2A.A", "from": "OLD_NET_1", "to": "OLD_NET_2"},
                    {"pin": "G2A.A", "from": "OLD_NET_1", "to": "VCC"},
                ],
            },
            sess,
        )
        self.assertFalse(p_conf_mv["ok"])
        self.assertIn("CONFLICTING_PIN_MOVE", p_conf_mv["error"])

        # 4. Atomic 2-pin swap across two nets -> MUST SUCCEED!
        p_swap, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "move_pins": [
                    {"pin": "G1A.A", "from": "OLD_NET_1", "to": "OLD_NET_2"},
                    {"pin": "G1B.A", "from": "OLD_NET_2", "to": "OLD_NET_1"},
                ],
                "validate": "erc",
            },
            sess,
        )
        self.assertTrue(p_swap["ok"], p_swap)
        rev_good = sess["netlist_rev"]

        # 5. Exact #093 pattern: direct single-gate self-feedback (G1C.A + G1C.Y in same net) -> HARD REJECT!
        p_self_osc, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [{"id": "G1C", "chip": "74HC04", "unit": "C"}],
                "connect": [{"net": "SELF_LOOP", "nodes": ["G1C.A", "G1C.Y"]}],
                "validate": "erc",
            },
            sess,
        )
        self.assertFalse(p_self_osc["ok"], p_self_osc)
        self.assertEqual(p_self_osc.get("code"), "COMB_FEEDBACK_OSCILLATION")
        self.assertEqual(sess["netlist_rev"], rev_good)

        # 6. 3-stage inverter ring oscillator -> HARD REJECT!
        p_ring3, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "G1D", "chip": "74HC04", "unit": "D"},
                    {"id": "G1E", "chip": "74HC04", "unit": "E"},
                    {"id": "G1F", "chip": "74HC04", "unit": "F"},
                ],
                "connect": [
                    {"net": "R1", "nodes": ["G1D.Y", "G1E.A"]},
                    {"net": "R2", "nodes": ["G1E.Y", "G1F.A"]},
                    {"net": "R3", "nodes": ["G1F.Y", "G1D.A"]},
                ],
                "validate": "erc",
            },
            sess,
        )
        self.assertFalse(p_ring3["ok"], p_ring3)
        self.assertEqual(p_ring3.get("code"), "COMB_FEEDBACK_OSCILLATION")
        self.assertEqual(sess["netlist_rev"], rev_good)

        # 7. Legitimate 2-gate SR NAND latch -> ALLOWED (convergent bistable, NOT rejected)!
        sid_sr = "ut_r10_sr_" + uuid.uuid4().hex[:8]
        sess_sr = app._get_session(sid_sr)
        self.addCleanup(app._delete_session, sid_sr)
        p_sr, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1A", "chip": "74HC00", "unit": "A"},
                    {"id": "U1B", "chip": "74HC00", "unit": "B"},
                ],
                "add_inputs": [
                    {"name": "S_N", "kind": "signal", "default": 1},
                    {"name": "R_N", "kind": "signal", "default": 1},
                ],
                "add_outputs": [{"name": "Q", "net": "Q"}, {"name": "QN", "net": "QN"}],
                "connect": [
                    {"net": "S_N", "nodes": ["S_N", "U1A.A"]},
                    {"net": "R_N", "nodes": ["R_N", "U1B.B"]},
                    {"net": "Q", "nodes": ["U1A.Y", "U1B.A"]},
                    {"net": "QN", "nodes": ["U1B.Y", "U1A.B"]},
                ],
                "validate": "erc",
            },
            sess_sr,
        )
        self.assertTrue(p_sr["ok"], p_sr)

    def test_p0_3_p0_4_p2_1_hierarchical_semantics_histogram_dry_run_best_cp_and_verify_transition(self) -> None:
        sid = "ut_r10_diag_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        sess["inventory_overrides"] = {"74HC161": 2, "74HC191": 2, "74HC00": 2, "74HC04": 2, "74HC20": 4}

        # Build 2x 74HC161 + 1x 74HC191 where U2.LD_N has inverted polarity (~(MIN_5_N & MIN_9_N))
        # and U3.LOAD_N has async reload at 11 (instead of 12)!
        app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1", "chip": "74HC161", "unit": "A"},
                    {"id": "U2", "chip": "74HC161", "unit": "A"},
                    {"id": "U3", "chip": "74HC191", "unit": "A"},
                    {"id": "G3A", "chip": "74HC00", "unit": "A"},
                ],
                "add_inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
                "add_outputs": [{"name": "U2Q0", "net": "U2_Q0"}, {"name": "U3Q0", "net": "U3_Q0"}],
                "connect": [{"net": "CLK", "nodes": ["CLK", "U1.CLK", "U2.CLK", "U3.CLK"]}],
                "tie_pins": {
                    "VCC": ["U1.CLR_N", "U1.ENP", "U1.ENT", "U2.CLR_N", "U2.ENP"],
                    "GND": [
                        "U1.D0", "U1.D1", "U1.D2", "U1.D3",
                        "U2.D0", "U2.D1", "U2.D2", "U2.D3",
                        "U3.D0", "U3.D1", "U3.D2", "U3.D3", "U3.D_U",
                    ],
                },
                "validate": "none",
            },
            sess,
        )
        # Synthesize MIN_9_N (U1==9), MIN_5_N (U2==5), MIN_9 (~MIN_9_N -> U2.ENT), MIN_END_N (~(MIN_9 & MIN_5) -> U3.CTEN_N), HR_11_N (U3==11 -> U3.LOAD_N)
        app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U1.Q3", "Q2": "U1.Q2", "Q1": "U1.Q1", "Q0": "U1.Q0"},
                "outputs": [{"net": "MIN_9_N", "bus": ["Q3", "Q2", "Q1", "Q0"], "predicate": {"op": "eq", "value": 9}, "active_level": 0, "targets": ["U1.LD_N"]}],
                "validate": "none",
            },
            sess,
        )
        app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U2.Q3", "Q2": "U2.Q2", "Q1": "U2.Q1", "Q0": "U2.Q0"},
                "outputs": [{"net": "MIN_5_N", "bus": ["Q3", "Q2", "Q1", "Q0"], "predicate": {"op": "eq", "value": 5}, "active_level": 0}],
                "validate": "none",
            },
            sess,
        )
        app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"MIN_9_N": "MIN_9_N", "MIN_5_N": "MIN_5_N"},
                "outputs": [
                    {"net": "MIN_9", "expr": "~MIN_9_N", "targets": ["U2.ENT"]},
                    {"net": "MIN_END_N", "expr": "~(~MIN_9_N & ~MIN_5_N)", "targets": ["U3.CTEN_N"]},
                ],
                "validate": "none",
            },
            sess,
        )
        app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U3.Q3", "Q2": "U3.Q2", "Q1": "U3.Q1", "Q0": "U3.Q0"},
                "outputs": [{"net": "HR_11_N", "bus": ["Q3", "Q2", "Q1", "Q0"], "predicate": {"op": "eq", "value": 11}, "active_level": 0, "targets": ["U3.LOAD_N"]}],
                "validate": "none",
            },
            sess,
        )
        # Buggy U2.LD_N = G3A.Y = NAND(MIN_5_N, MIN_9_N) (inverted polarity!)
        p_bug, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "connect": [
                    {"net": "MIN_5_N", "nodes": ["G3A.A"]},
                    {"net": "MIN_9_N", "nodes": ["G3A.B"]},
                    {"net": "BAD_LD_N", "nodes": ["G3A.Y", "U2.LD_N"]},
                ],
                "validate": "erc",
            },
            sess,
        )
        self.assertTrue(p_bug["ok"], p_bug)

        # 1. Hierarchical semantics must expand 8-input U2.LD_N cleanly (NOT opaque 'comb(8 inputs: ...)')
        sem = p_bug.get("circuit_semantics") or simulator.summarize_netlist_semantics(sess["draft_netlist"])
        u2_ld_txt = sem["sequential_devices"]["U2"]["sync_load"]
        self.assertNotIn("comb(8 inputs", u2_ld_txt)
        self.assertIn("MIN_5_N", u2_ld_txt)
        self.assertIn("MIN_9_N", u2_ld_txt)

        # 2. Priority-aware causal trace + control_histogram + actions point directly at U2.LD_N!
        ev_u2 = p_bug["event_diagnostics"]["registers"]["U2"]
        self.assertIn("control_histogram", ev_u2)
        self.assertGreater(ev_u2["actions"].get("load", 0), 10)
        u2_finding = next(f for f in p_bug["event_diagnostics"]["causal_findings"] if f["component"] == "U2")
        self.assertIn("U2.LD_N", u2_finding["driver_trace"])

        # 3. verify_transition catches BOTH U2 inverted LD_N (loads at U1=0,U2=1 instead of holding!) AND U3 same-phase async reload at 11!
        vt_res, _, _ = app._execute_tool(
            "verify_transition",
            {
                "initial_states": [
                    {"U1": 0, "U2": 1, "U3": 0},
                    {"U1": 9, "U2": 5, "U3": 10},
                ],
                "rules": [
                    {"name": "u2_holds_on_u1_0", "target": "U2", "when": {"U1": 0, "U2": 1}, "expect_action": "hold", "expect_next": 1},
                    {"name": "u3_reaches_11_visibly", "target": "U3", "when": {"U1": 9, "U2": 5, "U3": 10}, "expect_next": 11, "check_at": "after_settle"},
                ],
            },
            sess,
        )
        self.assertFalse(vt_res["ok"])
        self.assertEqual(vt_res["failed_rules"], 2)
        by_name = {r["name"]: r for r in vt_res["results"]}
        self.assertEqual(by_name["u2_holds_on_u1_0"]["first_counterexample"]["actual_action"], "load")
        self.assertIn("U2.LD_N", by_name["u2_holds_on_u1_0"]["first_counterexample"]["driver_trace"])
        self.assertTrue(by_name["u3_reaches_11_visibly"]["first_counterexample"]["same_phase_async_reload"])
        self.assertEqual(by_name["u3_reaches_11_visibly"]["first_counterexample"]["after_edge_val"], 11)
        self.assertEqual(by_name["u3_reaches_11_visibly"]["first_counterexample"]["after_settle_val"], 0)

        # 4. dry_run=true preview of fixing U2.LD_N -> MIN_END_N does NOT mutate rev, yet shows U2 counting!
        rev_before_dry = sess["netlist_rev"]
        dry_res, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "dry_run": True,
                "move_pins": [{"pin": "U2.LD_N", "from": "BAD_LD_N", "to": "MIN_END_N"}],
                "cycles": 65,
            },
            sess,
        )
        self.assertTrue(dry_res["dry_run"])
        self.assertFalse(dry_res["applied"])
        self.assertEqual(sess["netlist_rev"], rev_before_dry)
        self.assertGreater(dry_res["preview_sim"]["candidate"]["registers"]["U2"]["visible_changes"], 0)

        # 5. Commit the fix -> best_known_checkpoint updates; then regressing U2.ENT emits regression_warning!
        app._execute_tool(
            "patch_netlist",
            {"move_pins": [{"pin": "U2.LD_N", "from": "BAD_LD_N", "to": "MIN_END_N"}], "validate": "erc", "auto_sim": False},
            sess,
        )
        sim_good, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 65,
                "assertions": [
                    {"type": "reg_range", "reg": "U1", "min": 0, "max": 9},
                    {"type": "reg_range", "reg": "U2", "min": 0, "max": 5},
                ],
            },
            sess,
        )
        self.assertTrue(sim_good["ok"], sim_good)
        best_rev = sess["netlist_rev"]
        self.assertEqual(sim_good.get("best_known_rev"), best_rev)

        # Now intentionally regress U2.LD_N back to BAD_LD_N and verify regression_warning + best_known_rev preserved!
        app._execute_tool(
            "patch_netlist",
            {"move_pins": [{"pin": "U2.LD_N", "from": "MIN_END_N", "to": "BAD_LD_N"}], "validate": "erc", "auto_sim": False},
            sess,
        )
        sim_reg, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 65,
                "assertions": [
                    {"type": "reg_range", "reg": "U1", "min": 0, "max": 9},
                    {"type": "reg_range", "reg": "U2", "min": 0, "max": 5},
                ],
            },
            sess,
        )
        self.assertEqual(sim_reg.get("best_known_rev"), best_rev)
        self.assertIn("回归告警", str(sim_reg.get("regression_warning") or ""))

    def test_p1_1_p1_3_p2_2_compact_sim_atomic_compaction_derive_predicate_and_checklist(self) -> None:
        import logic_verifier

        # 1. P1-3: check_predicate missing candidate -> structured MISSING_CANDIDATE; derive_predicate -> exact & domain expr!
        miss = logic_verifier.run_verify_logic({
            "mode": "check_predicate",
            "bus": ["Q3", "Q2", "Q1", "Q0"],
            "expected": {"op": "eq", "value": 9},
            "active_level": 0,
        })
        self.assertFalse(miss["ok"])
        self.assertEqual(miss["code"], "MISSING_CANDIDATE")
        self.assertEqual(miss["field"], "candidate")

        drv = logic_verifier.run_verify_logic({
            "mode": "derive_predicate",
            "bus": ["Q3", "Q2", "Q1", "Q0"],
            "expected": {"op": "eq", "value": 9},
            "active_level": 0,
            "domain": {"min": 0, "max": 9},
        })
        self.assertTrue(drv["ok"])
        self.assertEqual(drv["exact_expr"], "~(Q3 & ~Q2 & ~Q1 & Q0)")
        self.assertEqual(drv["domain_simplified_expr"], "~(Q3 & Q0)")

        # 2. P1-1: _compact_sim_for_llm trims huge 725-cycle + self_start payload to < 6KB!
        huge_sim = {
            "ok": True,
            "mode": "sequential",
            "converged": True,
            "sequences": {f"O{i}": "01" * 365 for i in range(8)},
            "cycle_info": {"period": 720, "main_cycle": [f"{k:012b}" for k in range(720)], "cycles": 725},
            "self_start": {
                "checked": True,
                "is_self_starting": True,
                "exhaustive": True,
                "states_checked": 4096,
                "total_states": 4096,
                "converging_paths": {f"{k:012b}": ["000"] * 10 for k in range(500)},
                "trapped_states": [],
            },
            "states": [{"cycle": k, "phase": "run", "state_bits": "0000", "regs": {"U1": "0000"}, "inputs": {"CLK": 1}, "outputs": {"O0": 0}} for k in range(725)],
        }
        compact = app._compact_sim_for_llm(huge_sim, {"ok": True, "errors": [], "warnings": []})
        raw_len = len(json.dumps(compact, ensure_ascii=False))
        self.assertLess(raw_len, 6500, f"Compact sim payload too large: {raw_len} chars")
        self.assertEqual(compact["cycle_info"]["main_cycle_length"], 720)
        self.assertNotIn("converging_paths", compact["self_start"])
        self.assertEqual(compact["states_total"], 725)

        # 3. P1-1: _compact_history_messages preserves recent atomic assistant+tool rounds (never wipes tail=[])!
        tool_chain = [{"role": "user", "content": "设计计数器"}]
        for r in range(6):
            tool_chain.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{r}", "type": "function", "function": {"name": "patch_netlist", "arguments": "{}"}}]})
            tool_chain.append({"role": "tool", "tool_call_id": f"c{r}", "name": "patch_netlist", "content": f'{{"ok":true,"rev":{r+1}}}'})
        comp_h, cinfo = app._compact_history_messages(tool_chain, {}, keep_tail=4, use_llm=False, compact_reason="context_threshold")
        self.assertTrue(cinfo["compacted"])
        self.assertEqual(cinfo["reason"], "context_threshold")
        self.assertGreaterEqual(cinfo["retained_tail_messages"], 4)
        # First message after compaction_ack MUST be 'assistant' (never orphan 'tool')!
        self.assertEqual(comp_h[2]["role"], "assistant")

        # 4. P2-2: Persistent dynamic task_checklist tracks display_interface across compactions!
        sid_cl = "ut_r10_cl_" + uuid.uuid4().hex[:8]
        sess_cl = app._get_session(sid_cl)
        self.addCleanup(app._delete_session, sid_cl)
        sess_cl["initial_user_request"] = "设计12小时计时器并驱动共阴数码管显示"
        cl0 = app._sync_task_checklist(sess_cl)
        ids0 = [x["id"] for x in cl0]
        self.assertIn("display_interface", ids0)
        self.assertEqual(next(x["status"] for x in cl0 if x["id"] == "display_interface"), "pending")
        banner = app._format_draft_checkpoint_banner(
            sess_cl,
            {"netlist": {"components": [{"id": "U1", "chip": "74HC161"}], "nets": []}},
            netlist_rev=1,
        )
        self.assertIn("七段数码管显示", banner)

    def test_astra_round10_p0_p1_p2_counterexamples(self) -> None:
        """Permanent regression suite covering all Astra Round-10 P0/P1/P2 counterexamples."""
        import copy

        # Build ripple-clocked 2x 74HC161 (U1.Q0 -> U2.CLK)
        ripple_nl = {
            "title": "ripple_161",
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2", "chip": "74HC161", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "Q", "nodes": ["U1.Q0", "U2.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.ENP", "U1.ENT", "U1.LD_N", "U2.CLR_N", "U2.ENP", "U2.ENT", "U2.LD_N"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.D0", "U2.D1", "U2.D2", "U2.D3"]},
            ],
        }

        # P0-1: Unparseable expect_next, empty expectation, and typo `when` op MUST fail INVALID_RULES!
        for bad_rule in (
            [{"target": "U1", "expect_next": "bad"}],
            [{"target": "U1"}],
            [{"target": "U1", "when": {"U1": {"lte": 5}}, "expect_next": "+1"}],
        ):
            r_bad = simulator.verify_register_transitions(ripple_nl, bad_rule, cycles=2)
            self.assertFalse(r_bad["ok"], r_bad)
            self.assertEqual(r_bad.get("code"), "INVALID_RULES", r_bad)

        # P0-2: Ripple clock U1.Q0 -> U2.CLK MUST evaluate U2 on ripple rising edge; partial UNREACHED MUST have ok=False!
        r_rip = simulator.verify_register_transitions(
            ripple_nl,
            [
                {"target": "U1", "when": {"U1": 0}, "expect_next": 1},
                {"target": "U2", "when": {"U2": 0}, "expect_next": 1},
            ],
            initial_states=[{"U1": 0, "U2": 0}],
        )
        self.assertTrue(r_rip["ok"], r_rip)
        self.assertEqual(r_rip["status"], "PASS")
        self.assertEqual(r_rip["passed_rules"], 2)

        r_unr = simulator.verify_register_transitions(
            ripple_nl,
            [
                {"target": "U1", "when": {"U1": 0}, "expect_next": 1},
                {"target": "U2", "when": {"U2": 9}, "expect_next": 10},
            ],
            initial_states=[{"U1": 0, "U2": 0}],
        )
        self.assertFalse(r_unr["ok"], "UNREACHED rules MUST NEVER produce ok=True!")
        self.assertEqual(r_unr["status"], "INCONCLUSIVE")

        # P0-3: >64 probes, unknown reg, and out-of-range values MUST reject cleanly!
        r_65 = simulator.verify_register_transitions(
            ripple_nl, [{"target": "U1", "expect_next": "+1"}],
            initial_states=[{"U1": 0}] * 65,
        )
        self.assertFalse(r_65["ok"])
        self.assertEqual(r_65.get("code"), "TOO_MANY_PROBES")
        r_unk = simulator.verify_register_transitions(
            ripple_nl, [{"target": "U1", "expect_next": "+1"}],
            initial_states=[{"NO_REG": 0}],
        )
        self.assertEqual(r_unk.get("code"), "UNKNOWN_PROBE_REG")
        for bad_val in (16, -1):
            r_oob = simulator.verify_register_transitions(
                ripple_nl, [{"target": "U1", "expect_next": "+1"}],
                initial_states=[{"U1": bad_val}],
            )
            self.assertEqual(r_oob.get("code"), "INVALID_PROBE_VALUE")

        # P1-1: Constant-clamped 74HC00 (Y->A, B=GND) NOT rejected; gated ring EN=A&~B with default (0,0) IS rejected!
        clamped_nand = {
            "title": "clamped_nand",
            "components": [{"id": "U1A", "chip": "74HC00", "unit": "A"}],
            "inputs": [],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "Y", "nodes": ["U1A.Y", "U1A.A"]},
                {"name": "GND", "nodes": ["GND", "U1A.B"]},
            ],
        }
        osc_clamp = simulator.check_comb_oscillation(clamped_nand)
        self.assertTrue(osc_clamp["ok"], osc_clamp)

        gated_ring = {
            "title": "gated_ring",
            "components": [
                {"id": "U1", "chip": "74HC00", "unit": "A"},
                {"id": "U2", "chip": "74HC04", "unit": "A"},
                {"id": "U3", "chip": "74HC04", "unit": "A"},
                {"id": "U4", "chip": "74HC04", "unit": "A"},
                {"id": "U5", "chip": "74HC08", "unit": "A"},
            ],
            "inputs": [
                {"name": "A", "kind": "signal", "default": 0},
                {"name": "B", "kind": "signal", "default": 0},
            ],
            "outputs": [],
            "nets": [
                {"name": "A", "nodes": ["A", "U5.A"]},
                {"name": "B", "nodes": ["B", "U4.A"]},
                {"name": "BN", "nodes": ["U4.Y", "U5.B"]},
                {"name": "EN", "nodes": ["U5.Y", "U1.B"]},
                {"name": "X1", "nodes": ["U1.Y", "U2.A"]},
                {"name": "X2", "nodes": ["U2.Y", "U3.A"]},
                {"name": "X3", "nodes": ["U3.Y", "U1.A"]},
            ],
        }
        osc_gated = simulator.check_comb_oscillation(gated_ring)
        self.assertFalse(osc_gated["ok"], osc_gated)

        # P1-7: Unified edge action classifier matches actual chip hardware semantics
        self.assertEqual(simulator._classify_edge_action("74HC74", {"PRE_N": 0, "CLR_N": 1})[0], "preset")
        self.assertEqual(simulator._classify_edge_action("74HC161", {"CLR_N": 1, "LD_N": 1, "ENP": "X", "ENT": 0})[0], "unknown")
        self.assertEqual(simulator._classify_edge_action("74HC191", {"LOAD_N": 0, "CTEN_N": "X"})[0], "load")

        # P0-4 + P1-2 + P1-3 + P1-4 + P1-5: dry_run zero side-effects, cross-op conflict, best_cp eviction immunity, restore_draft clears last_sim!
        sid = "ut_r10_astra_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._execute_tool("simulate_netlist", {"netlist": ripple_nl, "cycles": 10, "assertions": [{"type": "reg_range", "reg": "U1", "min": 0, "max": 15}, {"type": "reg_range", "reg": "U2", "min": 0, "max": 15}]}, sess)
        best_rev = sess["netlist_rev"]

        # P0-4: dry_run + reset_draft MUST leave draft_checkpoints, turn_resets_used, netlist_rev, draft_netlist unchanged!
        cp_before = copy.deepcopy(sess["draft_checkpoints"])
        resets_before = sess["turn_resets_used"]
        rev_before = sess["netlist_rev"]
        dry_rst, _, _ = app._execute_tool(
            "patch_netlist",
            {"reset_draft": True, "dry_run": True, "reset_reason": "preview_rebuild", "add_components": [{"id": "G1A", "chip": "74HC04", "unit": "A"}]},
            sess,
        )
        self.assertTrue(dry_rst["dry_run"])
        self.assertEqual(sess["draft_checkpoints"], cp_before)
        self.assertEqual(sess["turn_resets_used"], resets_before)
        self.assertEqual(sess["netlist_rev"], rev_before)

        # P1-2: move_pins + set_nets silently dropping the moved pin MUST fail CROSS_OP_PIN_CONFLICT!
        p_xop, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "move_pins": [{"pin": "U1.D0", "from": "GND", "to": "VCC"}],
                "set_nets": [{"name": "VCC", "nodes": ["VCC", "U1.CLR_N"]}],
            },
            sess,
        )
        self.assertFalse(p_xop["ok"])
        self.assertIn("CROSS_OP_PIN_CONFLICT", p_xop["error"])

        # P1-3: Even after pushing 6 dummy checkpoints (evicting FIFO draft_checkpoints), restore_draft(rev=best_rev) STILL succeeds!
        for k in range(6):
            app._push_draft_checkpoint(sess, ripple_nl, reason=f"dummy_{k}")
        # P1-4: Trivial 1/1 assertion subset MUST NOT overwrite richer 2/2 best_known_checkpoint!
        app._execute_tool("patch_netlist", {"title": "changed_title", "validate": "none"}, sess)
        app._execute_tool("simulate_netlist", {"cycles": 10, "assertions": [{"type": "reg_range", "reg": "U1", "min": 0, "max": 15}]}, sess)
        self.assertEqual(sess["best_known_checkpoint"]["rev"], best_rev)

        # P1-3 + P1-5: restore_draft(rev=best_rev) succeeds AND clears last_sim so sim_slice does not leak stale traces!
        r_rest, _, _ = app._execute_tool("restore_draft", {"rev": best_rev}, sess)
        self.assertTrue(r_rest["ok"], r_rest)
        st_sl, _, _ = app._execute_tool("get_netlist_state", {"sim_slice": {"offset": 0, "limit": 5}}, sess)
        self.assertTrue(st_sl["sim_slice"]["stale"])
        self.assertEqual(st_sl["sim_slice"]["total"], 0)


class TestRound11ObservablesAcceptanceAndSpeed(unittest.TestCase):
    """Round-11 regression matrix: external display observables, anti-false-pass gates,
    contract drift, X/Z safety, checklist/BOM determinism, brief auto_sim, and safe replace_driver.
    """

    @staticmethod
    def _make_mod10_with_seg7(*, limit_to_12: bool = False, blank_15: bool = False, lamp_test: bool = False, inactive_com: bool = False, swap_segs: bool = False) -> dict:
        comps = [
            {"id": "U1", "chip": "74HC161", "unit": "A"},
            {"id": "D1", "chip": "74HC48", "unit": "A"},
            {"id": "SEG1", "chip": "SEG7_CC", "unit": "A"},
        ]
        nets = [
            {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
            {"name": "Q0", "nodes": ["U1.Q0", "D1.A"]},
            {"name": "Q1", "nodes": ["U1.Q1", "D1.B"]},
            {"name": "Q2", "nodes": ["U1.Q2", "D1.C"]},
            {"name": "Q3", "nodes": ["U1.Q3", "D1.D"]},
            {"name": "SEG_a", "nodes": ["D1.a", "SEG1.g" if swap_segs else "SEG1.a"]},
            {"name": "SEG_b", "nodes": ["D1.b", "SEG1.b"]},
            {"name": "SEG_c", "nodes": ["D1.c", "SEG1.c"]},
            {"name": "SEG_d", "nodes": ["D1.d", "SEG1.d"]},
            {"name": "SEG_e", "nodes": ["D1.e", "SEG1.e"]},
            {"name": "SEG_f", "nodes": ["D1.f", "SEG1.f"]},
            {"name": "SEG_g", "nodes": ["D1.g", "SEG1.a" if swap_segs else "SEG1.g"]},
        ]
        vcc_nodes = ["VCC", "U1.CLR_N", "U1.ENP", "U1.ENT", "D1.RBI_N"]
        gnd_nodes = ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]
        if lamp_test:
            gnd_nodes.append("D1.LT_N")
        else:
            vcc_nodes.append("D1.LT_N")
        if inactive_com:
            # External blanking via 74HC48 BI_RBO_N = GND (ERC-clean active-low blanking)
            gnd_nodes.append("D1.BI_RBO_N")
            gnd_nodes.append("SEG1.COM")
        else:
            gnd_nodes.append("SEG1.COM")

        if blank_15:
            # Force U1.LD_N = GND with D0..D3 = VCC (15) -> 74HC48 receives BCD 15 (blanking code)
            gnd_nodes = [n for n in gnd_nodes if not n.startswith("U1.D")]
            vcc_nodes.extend(["U1.D0", "U1.D1", "U1.D2", "U1.D3"])
            gnd_nodes.append("U1.LD_N")
        elif limit_to_12:
            # Mod-12 (0..11) feeding 74HC48 -> hits illegal BCD 10, 11!
            comps.extend([
                {"id": "G1A", "chip": "74HC04", "unit": "A"},
                {"id": "G2A", "chip": "74HC20", "unit": "A"},
            ])
            nets.extend([
                {"name": "N_Q2", "nodes": ["G1A.Y", "G2A.B"]},
                {"name": "U1_LD_N", "nodes": ["G2A.Y", "U1.LD_N"]},
            ])
            # Q3=1, Q2=0, Q1=1, Q0=1 -> 11 (1011)
            for n in nets:
                if n["name"] == "Q2": n["nodes"].append("G1A.A")
                if n["name"] == "Q3": n["nodes"].append("G2A.A")
                if n["name"] == "Q1": n["nodes"].append("G2A.C")
                if n["name"] == "Q0": n["nodes"].append("G2A.D")
        else:
            # Mod-10 (0..9): sync load at 9 (1001)
            comps.extend([
                {"id": "G1A", "chip": "74HC04", "unit": "A"},
                {"id": "G1B", "chip": "74HC04", "unit": "B"},
                {"id": "G2A", "chip": "74HC20", "unit": "A"},
            ])
            nets.extend([
                {"name": "N_Q2", "nodes": ["G1A.Y", "G2A.B"]},
                {"name": "N_Q1", "nodes": ["G1B.Y", "G2A.C"]},
                {"name": "U1_LD_N", "nodes": ["G2A.Y", "U1.LD_N"]},
            ])
            for n in nets:
                if n["name"] == "Q2": n["nodes"].append("G1A.A")
                if n["name"] == "Q1": n["nodes"].append("G1B.A")
                if n["name"] == "Q3": n["nodes"].append("G2A.A")
                if n["name"] == "Q0": n["nodes"].append("G2A.D")

        nets.append({"name": "VCC", "nodes": vcc_nodes})
        nets.append({"name": "GND", "nodes": gnd_nodes})
        return {
            "title": "mod_counter_seg7",
            "components": comps,
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [],
            "nets": nets,
        }

    def test_r11_p0_observables_bcd_gate_and_non_false_positive_matrix(self):
        """External SEG7 observables catch non-decimal 10..14 & swapped segs even with outputs=[],
        while NEVER false-flagging legal code-15 blanking, LT_N=0 lamp test, or unselected COM."""
        # 1. Valid mod-10 with SEG7_CC (outputs=[]): 0 anomalies, exact display_sequence PASS
        valid_nl = self._make_mod10_with_seg7()
        sim_ok = simulator.simulate_netlist(valid_nl, cycles=12, reset_cycles=1)
        self.assertTrue(sim_ok["ok"])
        obs = sim_ok["observables"]
        self.assertTrue(obs["has_displays"])
        self.assertEqual(obs["total_non_decimal_ticks"], 0)
        self.assertEqual(obs["total_invalid_seg_ticks"], 0)
        self.assertEqual(obs["display_sequence"][:11], [str(i % 10) for i in range(11)])
        self.assertTrue(sim_ok["reset_evidence"]["initialized_by_simulator_zero"])
        self.assertFalse(sim_ok["reset_evidence"]["has_hardware_reset_input"])

        spec_ok = app._import_logic_verifier().evaluate_spec_assertions(
            sim_ok,
            [
                {"type": "display_sequence", "decimal_only": True},
                {"type": "display_sequence", "expected": [str(i) for i in range(10)]},
            ],
        )
        self.assertEqual(spec_ok["status"], "SPEC_PASS", spec_ok)

        # 2. Illegal mod-12 feeding 74HC48 -> MUST block SPEC_PASS & render_schematic even with weak assertions!
        bad_nl = self._make_mod10_with_seg7(limit_to_12=True)
        sid = "ut_r11_obs_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        sim_res, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": bad_nl,
                "cycles": 15,
                "assertions": [
                    {"type": "reg_range", "reg": "U1", "min": 0, "max": 11},
                    {"type": "period", "expected": 12},
                ],
            },
            sess,
        )
        self.assertFalse(sim_res["ok"])
        self.assertEqual(sim_res["validation_status"], "SPEC_FAIL")
        self.assertEqual(sim_res.get("code"), "DISPLAY_OBSERVABLE_FAIL")
        self.assertGreater(sim_res["observables"]["total_non_decimal_ticks"], 0)
        # Render MUST also be blocked!
        rend_bad, _, _ = app._execute_tool("render_schematic", {}, sess)
        self.assertFalse(rend_bad["ok"])

        # 3. Swapped segment lines (a<->g) -> MUST catch invalid segment pattern!
        swap_nl = self._make_mod10_with_seg7(swap_segs=True)
        sim_sw = simulator.simulate_netlist(swap_nl, cycles=12, reset_cycles=1)
        self.assertGreater(sim_sw["observables"]["total_invalid_seg_ticks"], 0)

        # 4. Non-false-positive matrix: legal code-15 blanking, LT_N=0 lamp test, inactive COM!
        blank_nl = self._make_mod10_with_seg7(blank_15=True)
        sim_bl = simulator.simulate_netlist(blank_nl, cycles=6, reset_cycles=1)
        self.assertEqual(sim_bl["observables"]["total_non_decimal_ticks"], 0)
        self.assertEqual(sim_bl["observables"]["total_invalid_seg_ticks"], 0)
        self.assertIsNone(app._evaluate_display_gate(sess, sim_bl))
        self.assertEqual(
            app._import_logic_verifier().evaluate_spec_assertions(sim_bl, [{"type": "display_sequence", "decimal_only": True, "allow_blank": True}])["status"],
            "SPEC_PASS",
        )
        self.assertEqual(
            app._import_logic_verifier().evaluate_spec_assertions(sim_bl, [{"type": "display_sequence", "decimal_only": True, "allow_blank": False}])["status"],
            "SPEC_FAIL",
        )

        lt_nl = self._make_mod10_with_seg7(lamp_test=True)
        sim_lt = simulator.simulate_netlist(lt_nl, cycles=6, reset_cycles=1)
        self.assertEqual(sim_lt["observables"]["total_non_decimal_ticks"], 0)
        self.assertIsNone(app._evaluate_display_gate(sess, sim_lt))

        inact_nl = self._make_mod10_with_seg7(inactive_com=True)
        sim_in = simulator.simulate_netlist(inact_nl, cycles=6, reset_cycles=1)
        self.assertTrue(sim_in["ok"], sim_in.get("erc"))
        self.assertEqual(sim_in["observables"]["total_non_decimal_ticks"], 0)
        self.assertGreater(sim_in["observables"]["displays"]["SEG1"]["blank_ticks"], 0)
        self.assertIsNone(app._evaluate_display_gate(sess, sim_in))
        # Also unit-verify read_observables() treats unselected COM=1 on SEG7_CC as inactive (not error)
        cn_u = simulator._CompiledNetlist(valid_nl)
        sim_u = simulator._Simulator(cn_u)
        sim_u.settle({"CLK": 0})
        sim_u.net_val["GND"] = 1  # Simulate unselected COM high in memory
        obs_u = sim_u.read_observables()
        self.assertEqual(obs_u["displays"]["SEG1"]["kind"], "inactive")

    def test_r11_p0_assertions_xz_cross_transition_and_contract_drift(self):
        """reg_range rejects X/Z, reg_coverage catches missing states, cross_transition catches early ripple carry,
        and cross-revision contract drift blocks silently widening failed bounds without display_sequence proof."""
        # 1. reg_range MUST FAIL on X/Z instead of skipping them!
        fake_sim_x = {
            "mode": "sequential",
            "states": [
                {"cycle": 0, "phase": "run", "regs": {"U1": "0000"}},
                {"cycle": 1, "phase": "run", "regs": {"U1": "XXXX"}},
                {"cycle": 2, "phase": "run", "regs": {"U1": "1001"}},
            ],
            "state_sequence": ["0000", "XXXX", "1001"],
            "cycle_info": {"period": None, "main_cycle": []},
        }
        lv_mod = app._import_logic_verifier()
        r_xz = lv_mod.evaluate_spec_assertions(fake_sim_x, [{"type": "reg_range", "reg": "U1", "min": 0, "max": 9}])
        self.assertEqual(r_xz["status"], "SPEC_FAIL", r_xz)

        # 2. reg_bounds vs reg_coverage: 0,9,0,9 passes reg_bounds(0,9) but FAILS reg_coverage(0..9)
        fake_sim_gap = {
            "mode": "sequential",
            "states": [
                {"cycle": 0, "phase": "run", "regs": {"U1": "0000"}},
                {"cycle": 1, "phase": "run", "regs": {"U1": "1001"}},
                {"cycle": 2, "phase": "run", "regs": {"U1": "0000"}},
            ],
            "state_sequence": ["0000", "1001", "0000"],
            "cycle_info": {"period": 2, "main_cycle": ["0000", "1001"]},
        }
        self.assertEqual(
            lv_mod.evaluate_spec_assertions(fake_sim_gap, [{"type": "reg_bounds", "reg": "U1", "min": 0, "max": 9}])["status"],
            "SPEC_PASS",
        )
        self.assertEqual(
            lv_mod.evaluate_spec_assertions(fake_sim_gap, [{"type": "reg_coverage", "reg": "U1", "min": 0, "max": 9}])["status"],
            "SPEC_FAIL",
        )

        # 3. cross_transition catches early advance (U2 increments on U1:8->9 instead of 9->0)
        early_carry_sim = {
            "mode": "sequential",
            "states": [
                {"cycle": t, "phase": "run", "regs": {"U1": f"{t % 10:04b}", "U2": f"{((t + 1) // 10) % 6:04b}"}}
                for t in range(15)
            ],
            "state_sequence": [],
            "cycle_info": {},
        }
        r_early = lv_mod.evaluate_spec_assertions(
            early_carry_sim,
            [{"type": "cross_transition", "source": "U1", "from": 9, "to": 0, "target": "U2", "expect_delta": 1, "mod": 6}],
        )
        self.assertEqual(r_early["status"], "SPEC_FAIL", r_early)
        self.assertEqual(r_early["first_failure"]["counterexample"]["tick"], 9)

        good_carry_sim = {
            "mode": "sequential",
            "states": [
                {"cycle": t, "phase": "run", "regs": {"U1": f"{t % 10:04b}", "U2": f"{(t // 10) % 6:04b}"}}
                for t in range(15)
            ],
            "state_sequence": [],
            "cycle_info": {},
        }
        r_good = lv_mod.evaluate_spec_assertions(
            good_carry_sim,
            [{"type": "cross_transition", "source": "U1", "from": 9, "to": 0, "target": "U2", "expect_delta": 1, "mod": 6}],
        )
        self.assertEqual(r_good["status"], "SPEC_PASS", r_good)

        # 4. Cross-revision SPEC_CONTRACT_DRIFT: failing U1 in [0,9] then changing circuit to 0..11 and widening assertion!
        sid = "ut_r11_drift_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        # First fail U1 in [0,9] on a free-running 4-bit counter (0..15)
        free_nl = {
            "title": "free_cnt",
            "components": [{"id": "U1", "chip": "74HC161", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
            ],
        }
        r1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": free_nl, "cycles": 18, "assertions": [{"type": "reg_range", "reg": "U1", "min": 0, "max": 9}]},
            sess,
        )
        self.assertEqual(r1["validation_status"], "SPEC_FAIL")
        # Now change electrical structure (add an inverter) and widen assertion to [0,15] -> MUST hit SPEC_CONTRACT_DRIFT!
        import copy
        mod_nl = copy.deepcopy(free_nl)
        mod_nl["components"].append({"id": "G1A", "chip": "74HC04", "unit": "A"})
        mod_nl["nets"].append({"name": "N_Q0", "nodes": ["U1.Q0", "G1A.A"]})
        r2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": mod_nl, "cycles": 18, "assertions": [{"type": "reg_range", "reg": "U1", "min": 0, "max": 15}]},
            sess,
        )
        self.assertFalse(r2["ok"])
        self.assertEqual(r2.get("code"), "SPEC_CONTRACT_DRIFT")
        self.assertEqual(r2["validation_status"], "SPEC_FAIL")

        # 5. best_known_checkpoint keeps >24 assertion signatures without truncation
        valid_nl = self._make_mod10_with_seg7()
        many_asserts = [{"type": "reg_bounds", "reg": "U1", "min": 0, "max": 9 + (k % 7)} for k in range(7)] + [
            {"type": "display_sequence", "expected": [str(i % 10) for i in range(1, 2 + k)]} for k in range(20)
        ]
        # Only need unique passing assertions >= 25
        many_asserts = [{"type": "display_sequence", "offset": 0, "expected": [str(i % 10) for i in range(k + 1)]} for k in range(10)] + [
            {"type": "display_sequence", "offset": 1, "expected": [str((i + 1) % 10) for i in range(k + 1)]} for k in range(10)
        ] + [
            {"type": "reg_bounds", "reg": "U1", "min": 0, "max": 9 + k} for k in range(6)
        ]
        sid2 = "ut_r11_26a_" + uuid.uuid4().hex[:8]
        sess2 = app._get_session(sid2)
        self.addCleanup(app._delete_session, sid2)
        r_many, _, _ = app._execute_tool("simulate_netlist", {"netlist": valid_nl, "cycles": 14, "assertions": many_asserts}, sess2)
        self.assertTrue(r_many["ok"], r_many)
        self.assertEqual(len(sess2["best_known_checkpoint"]["assertion_sigs"]), 26)

    def test_r11_p0_checklist_sync_fact_card_and_compaction_cache(self):
        """task_checklist syncs automatically after sim+render without get_netlist_state;
        deterministic fact card reports exact physical package BOM; compaction pins chip & logic caches."""
        sid = "ut_r11_sync_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        sess["initial_user_request"] = "用74HC161设计模10计数器并接七段数码管显示"
        app._sync_task_checklist(sess, sess["initial_user_request"])
        app._execute_tool("lookup_chip", {"chips": ["74HC161", "74HC48", "SEG7_CC"]}, sess)
        app._execute_tool(
            "verify_logic",
            {"mode": "derive_predicate", "bus": ["Q3", "Q2", "Q1", "Q0"], "expected": {"op": "eq", "value": 9}, "active_level": 0},
            sess,
        )

        valid_nl = self._make_mod10_with_seg7()
        r_sim, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": valid_nl, "cycles": 12, "assertions": [{"type": "period", "expected": 10}, {"type": "display_sequence", "decimal_only": True}]},
            sess,
        )
        self.assertTrue(r_sim["ok"], r_sim)
        r_ren, _, _ = app._execute_tool("render_schematic", {}, sess)
        self.assertTrue(r_ren["ok"], r_ren)
        # Never called get_netlist_state — checklist MUST already be 100% done!
        cl_map = {item["id"]: item["status"] for item in sess["task_checklist"]}
        self.assertEqual(cl_map["core_erc"], "done")
        self.assertEqual(cl_map["display_interface"], "done")
        self.assertEqual(cl_map["spec_verify"], "done")
        self.assertEqual(cl_map["render_deliver"], "done")

        # Fact card must reflect exact physical BOM (1x74HC161, 1x74HC48, 1x74HC04 [G1A+G1B merged!], 1x74HC20, 1xSEG7_CC)
        card = app._build_deterministic_delivery_fact_card(sess)
        self.assertIn("系统自动核验事实卡", card)
        self.assertIn("IC 4 片", card)
        self.assertIn("SPEC_PASS", card)
        self.assertIn("0 处非十进制", card)

        # Compaction injects deterministic [CHIP_INTERFACE_CACHE] and [LOGIC_DERIVATION_CACHE]
        hist = [
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "q2"},
            {"role": "assistant", "content": "a2"},
            {"role": "user", "content": "q3"},
            {"role": "assistant", "content": "a3"},
        ]
        comp_hist, cinfo = app._compact_history_messages(
            hist, sess["artifacts"], keep_tail=2, use_llm=False, sess=sess, initial_user_request=sess["initial_user_request"]
        )
        self.assertTrue(cinfo["compacted"])
        summary_body = comp_hist[0]["content"]
        self.assertIn("已查芯片接口速查", summary_body)
        self.assertIn("74HC161", summary_body)
        self.assertIn("近期已验证布尔推导缓存", summary_body)

    def test_r11_p1_brief_auto_sim_payload_and_safe_replace_driver(self):
        """Clean patch_netlist auto_sim stays compact (<=2.2KB); synthesize_comb replace_driver
        validates expected_driver, rejects shared fanout, and atomically replaces isolated single-gate driver."""
        sid = "ut_r11_p1_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        valid_nl = self._make_mod10_with_seg7()
        p_res, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "reset_draft": True,
                "title": "brief_check",
                "add_components": valid_nl["components"],
                "set_inputs": valid_nl["inputs"],
                "set_nets": valid_nl["nets"],
                "auto_sim": True,
            },
            sess,
        )
        self.assertTrue(p_res["ok"], p_res)
        self.assertTrue(p_res.get("auto_simulated"))
        payload_bytes = len(json.dumps(p_res, ensure_ascii=False).encode("utf-8"))
        self.assertLessEqual(payload_bytes, 2400, f"Expected brief auto_sim <=2.4KB, got {payload_bytes}B")
        self.assertNotIn("circuit_semantics", p_res)

        # Safe replace_driver on U1_LD_N currently driven by G2A.Y (74HC20)
        # 1) Missing replace_driver -> OUTPUT_NET_ALREADY_DRIVEN
        s_no, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U1.Q3", "Q2": "U1.Q2", "Q1": "U1.Q1", "Q0": "U1.Q0"},
                "outputs": [{"net": "U1_LD_N", "expr": "~(Q3 & ~Q2 & ~Q1 & Q0)"}],
            },
            sess,
        )
        self.assertFalse(s_no["ok"])
        self.assertEqual(s_no.get("code"), "OUTPUT_NET_ALREADY_DRIVEN")

        # 2) Wrong expected_driver -> DRIVER_MISMATCH
        s_bad, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U1.Q3", "Q2": "U1.Q2", "Q1": "U1.Q1", "Q0": "U1.Q0"},
                "outputs": [{"net": "U1_LD_N", "expr": "~(Q3 & ~Q2 & ~Q1 & Q0)", "replace_driver": {"expected_driver": "G99A.Y"}}],
            },
            sess,
        )
        self.assertFalse(s_bad["ok"])
        self.assertEqual(s_bad.get("code"), "DRIVER_MISMATCH")

        # 3) Matching expected_driver="G2A.Y" -> atomically replaces G2A, preserves U1.LD_N consumer, passes ERC & sim!
        s_ok, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U1.Q3", "Q2": "U1.Q2", "Q1": "U1.Q1", "Q0": "U1.Q0"},
                "outputs": [{"net": "U1_LD_N", "expr": "~(Q3 & ~Q2 & ~Q1 & Q0)", "replace_driver": {"expected_driver": "G2A.Y"}}],
            },
            sess,
        )
        self.assertTrue(s_ok["ok"], s_ok)
        self.assertTrue(s_ok.get("applied"))
        self.assertEqual(s_ok["synthesized"]["replaced_drivers"][0]["replaced_driver"], "G2A.Y")
        # Verify U1.LD_N still connected and mod-10 still works!
        sim_after = simulator.simulate_netlist(sess["draft_netlist"], cycles=12, reset_cycles=1)
        self.assertTrue(sim_after["ok"])
        self.assertEqual(sim_after["cycle_info"]["period"], 10)
        # P1-05: Replacing 4-input decode with simpler logic reports orphan upstream inverters!
        s_simple, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U1.Q3", "Q0": "U1.Q0"},
                "outputs": [{"net": "U1_LD_N", "expr": "~(Q3 & Q0)", "replace_driver": {"expected_driver": s_ok["synthesized"]["added_gates"][-1].split("(")[0] + ".Y"}}],
            },
            sess,
        )
        self.assertTrue(s_simple["ok"], s_simple)
        # P1-04: Same-net shared fanout (2 consumers on U1_LD_N) MUST be rejected unless authorized!
        p_fan, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [{"id": "Z9A", "chip": "74HC04", "unit": "A"}],
                "connect": [{"net": "U1_LD_N", "nodes": ["Z9A.A"]}],
                "auto_sim": False,
            },
            sess,
        )
        self.assertTrue(p_fan["ok"], p_fan)
        cur_drv = s_simple["synthesized"]["added_gates"][-1].split("(")[0] + ".Y"
        s_shared, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U1.Q3", "Q0": "U1.Q0"},
                "outputs": [{"net": "U1_LD_N", "expr": "~(Q3 & Q0)", "replace_driver": {"expected_driver": cur_drv}}],
            },
            sess,
        )
        self.assertFalse(s_shared["ok"])
        self.assertEqual(s_shared.get("code"), "UNSAFE_DRIVER_REPLACE")

    def test_r11_astra_adversarial_p0_p1_p2_counterexamples(self):
        """Permanent adversarial regression covering all Astra Round-11 P0/P1/P2 counterexamples."""
        import copy
        lv_mod = app._import_logic_verifier()

        # P0-01: Shortening simulation window (e.g. 15 -> 9 cycles) MUST NOT clear historical failure or allow render!
        bad_mod12 = self._make_mod10_with_seg7(limit_to_12=True)
        sid = "ut_r11_adv_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        r_fail, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": bad_mod12, "cycles": 15, "assertions": [{"type": "reg_range", "reg": "U1", "min": 0, "max": 9}]},
            sess,
        )
        self.assertFalse(r_fail["ok"])
        self.assertEqual(r_fail["validation_status"], "SPEC_FAIL")
        # Shorten to 10 cycles (ticks 0..9, avoiding ticks 10..11) -> MUST hit INSUFFICIENT_VERIFICATION_COVERAGE!
        r_short, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": bad_mod12, "cycles": 10, "assertions": [{"type": "reg_range", "reg": "U1", "min": 0, "max": 9}]},
            sess,
        )
        self.assertFalse(r_short["ok"])
        self.assertEqual(r_short.get("code"), "INSUFFICIENT_VERIFICATION_COVERAGE")
        ren_short, _, _ = app._execute_tool("render_schematic", {}, sess)
        self.assertFalse(ren_short["ok"])

        # P0-02: Explicit render_schematic(netlist=bad_mod12) on fresh session MUST NOT bypass display gate!
        sid_ren = "ut_r11_ren_" + uuid.uuid4().hex[:8]
        sess_ren = app._get_session(sid_ren)
        self.addCleanup(app._delete_session, sid_ren)
        r_direct_bad, _, _ = app._execute_tool("render_schematic", {"netlist": bad_mod12}, sess_ren)
        self.assertFalse(r_direct_bad["ok"])
        self.assertEqual(r_direct_bad.get("code"), "DISPLAY_OBSERVABLE_FAIL")

        # P0-03 & P0-04 & P0-05: decimal_only=true, 1-tick expected, reg_range->reg_bounds downgrade, and dropping assertions!
        valid_mod10 = self._make_mod10_with_seg7()
        sid_d = "ut_r11_drf_" + uuid.uuid4().hex[:8]
        sess_d = app._get_session(sid_d)
        self.addCleanup(app._delete_session, sid_d)
        r_f1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": valid_mod10, "cycles": 14, "assertions": [{"type": "reg_range", "reg": "U1", "min": 0, "max": 12}]},
            sess_d,
        )
        self.assertEqual(r_f1["validation_status"], "SPEC_FAIL")
        mod10_tweaked = copy.deepcopy(valid_mod10)
        mod10_tweaked["components"].append({"id": "G9A", "chip": "74HC04", "unit": "A"})
        for n in mod10_tweaked["nets"]:
            if n["name"] == "Q0":
                n["nodes"].append("G9A.A")
                break
        # 1) decimal_only=true MUST NOT clear drift!
        r_dec, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": mod10_tweaked, "cycles": 14, "assertions": [{"type": "display_sequence", "decimal_only": True}]},
            sess_d,
        )
        self.assertFalse(r_dec["ok"])
        self.assertEqual(r_dec.get("code"), "SPEC_CONTRACT_DRIFT")
        # 2) 1-tick expected=['0'] MUST NOT clear drift!
        r_1t, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": mod10_tweaked, "cycles": 14, "assertions": [{"type": "display_sequence", "expected": ["0"]}]},
            sess_d,
        )
        self.assertFalse(r_1t["ok"])
        self.assertEqual(r_1t.get("code"), "SPEC_CONTRACT_DRIFT")
        # 3) Downgrading reg_range[0,12] -> reg_bounds[0,12] MUST hit SPEC_CONTRACT_DRIFT!
        r_bnd, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": mod10_tweaked, "cycles": 14, "assertions": [{"type": "reg_bounds", "reg": "U1", "min": 0, "max": 12}]},
            sess_d,
        )
        self.assertFalse(r_bnd["ok"])
        self.assertEqual(r_bnd.get("code"), "SPEC_CONTRACT_DRIFT")
        # 4) Omitting assertions on a brand-new electrical revision still returns debug simulation output (simulated=True)
        #    while Round 14 P0-01 keeps validation_status=SPEC_FAIL, delivery_allowed=False, and blocks render_schematic!
        mod10_tweaked2 = copy.deepcopy(mod10_tweaked)
        mod10_tweaked2["components"].append({"id": "G9B", "chip": "74HC04", "unit": "B"})
        for n in mod10_tweaked2["nets"]:
            if n["name"] == "Q1":
                n["nodes"].append("G9B.A")
                break
        r_noa, _, _ = app._execute_tool("simulate_netlist", {"netlist": mod10_tweaked2, "cycles": 14}, sess_d)
        self.assertTrue(r_noa.get("simulated"))
        self.assertEqual(r_noa["validation_status"], "SPEC_FAIL")
        self.assertEqual(r_noa.get("delivery_allowed"), False)
        ren_noa, _, _ = app._execute_tool("render_schematic", {}, sess_d)
        self.assertFalse(ren_noa["ok"])
        self.assertEqual(ren_noa.get("code"), "UNRESOLVED_SPEC_OBLIGATIONS")

        # P1-02: Explicit user task switch clears old obligations cleanly without ghost constraints!
        app._sync_task_checklist(sess_d, "算了，重新做一个模10计数器", mutate=True)
        self.assertEqual(sess_d["session_failed_obligations"], [])

        # P0-06 + P1-03: Authorized allow_non_decimal survives render_schematic and stays scoped per display!
        sid_nd = "ut_r11_nd_" + uuid.uuid4().hex[:8]
        sess_nd = app._get_session(sid_nd)
        self.addCleanup(app._delete_session, sid_nd)
        r_nd_ok, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": bad_mod12, "cycles": 15, "assertions": [{"type": "display_sequence", "displays": ["SEG1"], "decimal_only": True, "allow_non_decimal": True}]},
            sess_nd,
        )
        self.assertTrue(r_nd_ok["ok"], r_nd_ok)
        r_nd_ren, _, _ = app._execute_tool("render_schematic", {}, sess_nd)
        self.assertTrue(r_nd_ren["ok"], r_nd_ren)

        # P1-06 + P1-08: Combinational SEG7 display_sequence & full lamp_test rejection under decimal_only!
        comb_seg_nl = {
            "title": "comb_seg7_zero",
            "components": [{"id": "D1", "chip": "74HC48", "unit": "A"}, {"id": "SEG1", "chip": "SEG7_CC", "unit": "A"}],
            "inputs": [{"name": "IN_A", "kind": "signal", "default": 0}],
            "outputs": [],
            "nets": [
                {"name": "IN_A", "nodes": ["IN_A", "D1.A"]},
                {"name": "GND", "nodes": ["GND", "D1.B", "D1.C", "D1.D", "SEG1.COM"]},
                {"name": "VCC", "nodes": ["VCC", "D1.LT_N", "D1.RBI_N"]},
                *[{"name": f"S_{s}", "nodes": [f"D1.{s}", f"SEG1.{s}"]} for s in "abcdefg"],
            ],
        }
        sim_comb = simulator.simulate_netlist(comb_seg_nl, mode="comb")
        r_comb_disp = lv_mod.evaluate_spec_assertions(sim_comb, [{"type": "display_sequence", "expected": ["0", "1"]}])
        self.assertEqual(r_comb_disp["status"], "SPEC_PASS", r_comb_disp)
        lt_nl = self._make_mod10_with_seg7(lamp_test=True)
        sim_lt = simulator.simulate_netlist(lt_nl, cycles=6, reset_cycles=1)
        self.assertEqual(
            lv_mod.evaluate_spec_assertions(sim_lt, [{"type": "display_sequence", "decimal_only": True}])["status"],
            "SPEC_FAIL",
        )

        # P1-07: cross_transition rejects degenerate mod=1!
        pre_mod1 = lv_mod.precheck_spec_assertions(
            valid_mod10,
            [{"type": "cross_transition", "source": "U1", "from": 9, "to": 0, "target": "U1", "expect_delta": 1, "mod": 1}],
        )
        self.assertFalse(pre_mod1["ok"])

        # P1-10: Mixed explicit-CLK vectors + auto-clock yields exact requested run_states count (14, not 13)!
        sim_mix = simulator.simulate_netlist(
            valid_mod10, cycles=14, reset_cycles=1, vectors=[{"CLK": 0}, {"CLK": 1}, {"CLK": 0}]
        )
        run_only = [s for s in sim_mix["states"] if s.get("phase") == "run"]
        self.assertEqual(len(run_only), 14)

        # P1-11 + P2-04: Cancelling display requirement survives subsequent sync AND read-only snapshot never mutates sess!
        sid_cl = "ut_r11_cl_" + uuid.uuid4().hex[:8]
        sess_cl = app._get_session(sid_cl)
        self.addCleanup(app._delete_session, sid_cl)
        sess_cl["initial_user_request"] = "用74HC161设计计数器并接数码管显示"
        app._sync_task_checklist(sess_cl, sess_cl["initial_user_request"])
        self.assertTrue(any(i["id"] == "display_interface" for i in sess_cl["task_checklist"]))
        app._sync_task_checklist(sess_cl, "不需要数码管显示")
        self.assertFalse(any(i["id"] == "display_interface" for i in sess_cl["task_checklist"]))
        app._sync_task_checklist(sess_cl)
        self.assertFalse(any(i["id"] == "display_interface" for i in sess_cl["task_checklist"]))
        snap_ro = app._snapshot_session(sess_cl, mutate_seq=False)
        self.assertFalse(any(i["id"] == "display_interface" for i in snap_ro["task_checklist"]))

        # P1-12: logic_derivation_cache preserves exact_expr AND domain scope!
        app._execute_tool(
            "verify_logic",
            {"mode": "derive_predicate", "bus": ["Q3", "Q2", "Q1", "Q0"], "expected": {"op": "eq", "value": 9}, "active_level": 0, "domain": {"min": 0, "max": 9}},
            sess_cl,
        )
        lcache_txt = app._format_logic_derivation_cache(sess_cl)
        self.assertIn("exact:", lcache_txt)
        self.assertIn("domain=", lcache_txt)


class TestRound12RuntimeControls(unittest.TestCase):
    """Round-12 regression suite covering R12-01..R12-16 general runtime controller invariants."""

    @staticmethod
    def _make_sse_response(
        *,
        content: str = "",
        reasoning: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
        reasoning_tokens: int | None = 0,
        prompt_tokens: int = 1200,
        completion_tokens: int = 80,
        finish_reason: str | None = None,
    ):
        chunks: list[dict[str, Any]] = []
        if reasoning:
            chunks.append({"choices": [{"delta": {"reasoning_content": reasoning}}]})
        if content:
            chunks.append({"choices": [{"delta": {"content": content}}]})
        if tool_calls:
            chunks.append({"choices": [{"delta": {"tool_calls": tool_calls}}]})
        fr = finish_reason or ("tool_calls" if tool_calls else "stop")
        usage: dict[str, Any] = {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens}
        if reasoning_tokens is not None:
            usage["completion_tokens_details"] = {"reasoning_tokens": reasoning_tokens}
        chunks.append({"choices": [{"delta": {}, "finish_reason": fr}], "usage": usage})
        import io
        raw = "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        buf = io.BytesIO(raw.encode("utf-8"))
        buf.status = 200  # type: ignore[attr-defined]
        return buf

    def _run_worker(
        self,
        *,
        sess: dict[str, Any],
        user_message: str,
        replies: list[Any],
        reasoning_effort: str = "auto",
        allow_repeat_last: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        captured_bodies: list[dict[str, Any]] = []
        idx = {"n": 0}

        def _fake_open(req, **kwargs):
            captured_bodies.append(json.loads(req.data.decode("utf-8")))
            pos = idx["n"]
            idx["n"] += 1
            if pos >= len(replies):
                if not allow_repeat_last:
                    raise AssertionError(f"Unexpected extra LLM request #{pos + 1} (only {len(replies)} mock replies provided)")
                item = replies[-1]
            else:
                item = replies[pos]
            return item(captured_bodies[-1], pos) if callable(item) else item

        sess["run_lock"].acquire()
        with patch.object(threading.Thread, "start") as mock_start:
            run = app._launch_background_run(
                sess=sess,
                user_message=user_message,
                turn_attachments=[],
                reasoning_effort=reasoning_effort,
                theme="light",
                auto_save=False,
            )
            mock_start.assert_called_once()
        self.addCleanup(app._RUNS.pop, run["id"], None)
        with (
            patch.object(app, "_check_strata_health", return_value={"strata_ready": True}),
            patch.object(app.NO_PROXY_OPENER, "open", side_effect=_fake_open),
        ):
            app._run_agent_worker(
                run=run,
                sess=sess,
                user_message=user_message,
                turn_attachments=[],
                reasoning_effort=reasoning_effort,
                theme="light",
                auto_save=False,
            )
        return run, captured_bodies

    def test_r12_01_02_03_06_replay_firewall_readonly_and_cross_tool_stall(self):
        """R12-01/02/03/06: Duplicate lookup_chip/verify_logic short-circuited, cross-tool readonly stall caught, dependency change allows re-read."""
        # R12-01: Repeat lookup_chip persistently -> 1st full, 2nd DUPLICATE_READ (<500B) & anti-loop, bounded auto-recovery then pauses!
        sid1 = "ut_r12_dup_lk_" + uuid.uuid4().hex[:8]
        sess1 = app._get_session(sid1)
        self.addCleanup(app._delete_session, sid1)
        lk_args = json.dumps({"queries": ["74HC191", "74HC00", "74HC04", "74HC48"]}, ensure_ascii=False)
        replies1 = [
            self._make_sse_response(
                reasoning="Checking chip pins.",
                reasoning_tokens=120,
                tool_calls=[{"index": 0, "id": f"lk_{i}", "function": {"name": "lookup_chip", "arguments": lk_args}}],
            )
            for i in range(12)
        ]
        run1, bodies1 = self._run_worker(sess=sess1, user_message="设计电路", replies=replies1)
        self.assertEqual(run1["status"], "paused")
        self.assertEqual(sess1["turn_history"][-1]["stop_reason"], "tool_replay_loop")
        self.assertEqual(sess1["turn_history"][-1]["auto_recoveries"], app.MAX_SAME_CAUSE_AUTO_RECOVERIES)
        all_tmsgs1 = [m for m in (sess1.get("archived_messages") or []) + sess1["messages"] if m.get("role") == "tool"]
        self.assertGreaterEqual(len(all_tmsgs1), 3)
        self.assertGreater(len(all_tmsgs1[0]["content"]), 1000)
        self.assertIn("DUPLICATE_READ", all_tmsgs1[1]["content"])
        self.assertLess(len(all_tmsgs1[1]["content"]), 500)
        # Round 3 request MUST have anti_loop sampling enabled after round 2 DUPLICATE_READ!
        self.assertEqual(bodies1[2].get("presence_penalty"), 0.8)

        # R12-02 + R12-06: Repeat verify_logic intercepted; dependency change on get_netlist_state allows legal re-check
        sid2 = "ut_r12_vl_" + uuid.uuid4().hex[:8]
        sess2 = app._get_session(sid2)
        self.addCleanup(app._delete_session, sid2)
        vl_args = json.dumps({"mode": "derive_predicate", "bus": ["Q1", "Q0"], "expected": {"op": "eq", "value": 3}, "active_level": 0})
        replies2 = [
            self._make_sse_response(
                reasoning="Derive predicate.",
                reasoning_tokens=90,
                tool_calls=[{"index": 0, "id": "vl1", "function": {"name": "verify_logic", "arguments": vl_args}}],
            ),
            self._make_sse_response(
                reasoning="Oops repeat verify.",
                reasoning_tokens=90,
                tool_calls=[{"index": 0, "id": "vl2", "function": {"name": "verify_logic", "arguments": vl_args}}],
            ),
            self._make_sse_response(
                reasoning="Now add a component to change netlist dependency.",
                reasoning_tokens=110,
                tool_calls=[{
                    "index": 0,
                    "id": "p1",
                    "function": {
                        "name": "patch_netlist",
                        "arguments": json.dumps({
                            "title": "Inv",
                            "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                            "add_inputs": [{"name": "A", "kind": "signal"}],
                            "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
                        }),
                    },
                }],
            ),
            self._make_sse_response(
                reasoning="Inspect state at rev 1.",
                reasoning_tokens=60,
                tool_calls=[{"index": 0, "id": "st1", "function": {"name": "get_netlist_state", "arguments": "{}"}}],
            ),
            self._make_sse_response(
                reasoning="Add output to change netlist dependency -> rev 2.",
                reasoning_tokens=60,
                tool_calls=[{
                    "index": 0,
                    "id": "p2",
                    "function": {
                        "name": "patch_netlist",
                        "arguments": json.dumps({"add_outputs": [{"name": "Y", "net": "Y"}]}),
                    },
                }],
            ),
            self._make_sse_response(
                reasoning="Re-inspect state at rev 2 (dependency changed -> MUST execute cleanly!).",
                reasoning_tokens=60,
                tool_calls=[{"index": 0, "id": "st2", "function": {"name": "get_netlist_state", "arguments": "{}"}}],
            ),
            self._make_sse_response(content="是否需要继续仿真验证？", reasoning="Ask user.", reasoning_tokens=40),
        ]
        run2, _ = self._run_worker(sess=sess2, user_message="先搭个反相器", replies=replies2)
        self.assertEqual(run2["status"], "completed")
        tmsgs2 = [m for m in sess2["messages"] if m.get("role") == "tool"]
        self.assertIn("DUPLICATE_READ", tmsgs2[1]["content"])
        self.assertNotIn("DUPLICATE_READ", tmsgs2[3]["content"])
        self.assertNotIn("DUPLICATE_READ", tmsgs2[5]["content"])

        # R12-03 (R16 referee-only): Normal read/verify/template exploration completes cleanly WITHOUT intrusive stall nudges!
        sid3 = "ut_r12_ro_" + uuid.uuid4().hex[:8]
        sess3 = app._get_session(sid3)
        self.addCleanup(app._delete_session, sid3)
        replies3 = [
            self._make_sse_response(reasoning="Step1", reasoning_tokens=50, tool_calls=[{"index": 0, "id": "a1", "function": {"name": "lookup_chip", "arguments": '{"query":"74HC00"}'}}]),
            self._make_sse_response(reasoning="Step2", reasoning_tokens=50, tool_calls=[{"index": 0, "id": "a2", "function": {"name": "verify_logic", "arguments": vl_args}}]),
            self._make_sse_response(reasoning="Step3", reasoning_tokens=50, tool_calls=[{"index": 0, "id": "a3", "function": {"name": "list_lab_templates", "arguments": "{}"}}]),
            self._make_sse_response(reasoning="Step4", reasoning_tokens=50, tool_calls=[{"index": 0, "id": "a4", "function": {"name": "get_netlist_state", "arguments": "{}"}}]),
            self._make_sse_response(content="已汇总基础资料。", reasoning="Done", reasoning_tokens=40),
        ]
        run3, _ = self._run_worker(sess=sess3, user_message="帮我设计一个逻辑电路", replies=replies3)
        self.assertEqual(run3["status"], "completed")
        nudge_kinds3 = [t.get("nudge_kind") for t in sess3["round_telemetry"]]
        self.assertFalse(any(k in ("pre_draft_stall", "readonly_stall") for k in nudge_kinds3), nudge_kinds3)

    def test_r12_04_05_write_tx_already_applied_and_comb_synth_safety(self):
        """R12-04/05: Identical committed patch_netlist & synthesize_comb return ALREADY_APPLIED without bumping rev or breaking comb_synth driver safety."""
        sid = "ut_r12_wtx_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        p_args = json.dumps({
            "title": "CombTest",
            "add_components": [{"id": "U1", "chip": "74HC161", "unit": "A"}],
            "add_inputs": [{"name": "CLK", "kind": "clock"}],
            "connect": [
                {"net": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"net": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.ENP", "U1.ENT"]},
                {"net": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"net": "Q0", "nodes": ["U1.Q0"]},
                {"net": "Q1", "nodes": ["U1.Q1"]},
            ],
        })
        s_args = json.dumps({
            "input_map": {"Q1": "U1.Q1", "Q0": "U1.Q0"},
            "outputs": [{"net": "LD_N_SIG", "expr": "~(Q1 & Q0)", "targets": ["U1.LD_N"]}],
            "apply": True,
        })
        replies = [
            self._make_sse_response(reasoning="Init counter", reasoning_tokens=80, tool_calls=[{"index": 0, "id": "p1", "function": {"name": "patch_netlist", "arguments": p_args}}]),
            self._make_sse_response(reasoning="Accidental replay patch", reasoning_tokens=80, tool_calls=[{"index": 0, "id": "p2", "function": {"name": "patch_netlist", "arguments": p_args}}]),
            self._make_sse_response(reasoning="Synth feedback", reasoning_tokens=80, tool_calls=[{"index": 0, "id": "s1", "function": {"name": "synthesize_comb", "arguments": s_args}}]),
            self._make_sse_response(reasoning="Accidental replay synth", reasoning_tokens=80, tool_calls=[{"index": 0, "id": "s2", "function": {"name": "synthesize_comb", "arguments": s_args}}]),
            self._make_sse_response(content="是否需要继续仿真验证？", reasoning="Ask", reasoning_tokens=40),
        ]
        run, _ = self._run_worker(sess=sess, user_message="搭建计数器反馈", replies=replies)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(sess["netlist_rev"], 2)  # Only p1 and s1 incremented rev!
        tmsgs = [json.loads(m["content"]) for m in sess["messages"] if m.get("role") == "tool"]
        self.assertEqual(tmsgs[1].get("code"), "ALREADY_APPLIED")
        self.assertEqual(tmsgs[3].get("code"), "ALREADY_APPLIED")
        # Direct comb_synth driver protection remains strictly intact when different expr tries to overwrite LD_N_SIG
        conflict_res, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q1": "U1.Q1", "Q0": "U1.Q0"},
                "outputs": [{"net": "LD_N_SIG", "expr": "Q1 & Q0"}],
                "apply": True,
            },
            sess,
        )
        self.assertFalse(conflict_res["ok"])

    def test_r12_07_08_09_10_degraded_health_machine_and_cross_turn_persistence(self):
        """R12-07..10 (R16 referee-only): EMPTY reasoning (direct tool calls) is tracked passively without checkpoint compaction,
        write-blocking, or auto-pause; malformed tool exhaustion still pauses cleanly with deterministic report."""
        sid = "ut_r12_deg_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        write_replies = []
        for idx_r, unit_ch in enumerate(("A", "B", "C", "D", "E", "F")):
            comp_id = f"U1{unit_ch}"
            args_r = json.dumps({
                "title": "DegradedWrites",
                "add_components": [{"id": comp_id, "chip": "74HC04", "unit": unit_ch}],
                "add_inputs": [{"name": f"IN{idx_r}", "kind": "signal"}],
                "connect": [
                    {"net": f"IN{idx_r}", "nodes": [f"IN{idx_r}", f"{comp_id}.A"]},
                    {"net": f"OUT{idx_r}", "nodes": [f"{comp_id}.Y"]},
                ],
            })
            write_replies.append(
                self._make_sse_response(
                    content=f"步{idx_r + 1}",
                    reasoning="",
                    reasoning_tokens=1,
                    tool_calls=[{"index": 0, "id": f"w{idx_r}", "function": {"name": "patch_netlist", "arguments": args_r}}],
                )
            )
        write_replies.append(self._make_sse_response(content="已搭完6级反相器，请问是否需要直接仿真出图？", reasoning="", reasoning_tokens=1))
        run1, _ = self._run_worker(sess=sess, user_message="搭建逻辑电路", replies=write_replies)
        self.assertEqual(run1["status"], "completed", run1)
        self.assertEqual(sess["netlist_rev"], 6)
        self.assertFalse(sess["agent_health"]["recovery_attempted"])
        self.assertGreaterEqual(sess["agent_health"]["total_degraded_rounds"], 6)
        self.assertEqual(sess["agent_health"]["state"], "HEALTHY")
        # Explicit new task switch resets agent_health cleanly via task_epoch increment
        old_ep = sess["task_epoch"]
        app._sync_task_checklist(sess, "重新做一个全新的反相器电路", mutate=True)
        self.assertEqual(sess["task_epoch"], old_ep + 1)
        self.assertEqual(sess["agent_health"]["state"], "HEALTHY")
        self.assertEqual(sess["agent_health"]["total_degraded_rounds"], 0)

        # R12-09: Repeated malformed tool calls still pause cleanly after bounded retries & record round_summaries
        sid_m = "ut_r12_mal_" + uuid.uuid4().hex[:8]
        sess_m = app._get_session(sid_m)
        self.addCleanup(app._delete_session, sid_m)
        mal_replies = [
            self._make_sse_response(content='准备接线 <tool_call>{"name": "patch_netlist", "arguments": {bad</tool_call>', reasoning="", reasoning_tokens=1)
            for _ in range(12)
        ]
        run_m, _ = self._run_worker(sess=sess_m, user_message="搭建电路", replies=mal_replies)
        self.assertEqual(run_m["status"], "paused")
        self.assertEqual(sess_m["turn_history"][-1]["stop_reason"], "malformed_tool_exhausted")
        self.assertGreaterEqual(len(sess_m["round_summaries"]), 3)
        self.assertTrue(sess_m["round_telemetry"][-1]["reasoning_degraded"])
        self.assertEqual(sess_m["messages"][-1]["role"], "assistant")
        self.assertIn("运行已暂停", sess_m["messages"][-1]["content"])

    def test_r12_11_compaction_idempotent_no_nesting_or_truncation(self):
        """R12-11: Repeated non-LLM recovery compaction NEVER nests [历史对话摘要] or truncates old summary into '- 7；重置'."""
        sid = "ut_r12_cmp_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        sess["initial_user_request"] = "用74HC191设计12小时计时器"
        sess["looked_up_chips"] = ["74HC191", "74HC48"]
        hist = [
            {"role": "user", "content": "用74HC191设计12小时计时器"},
            {"role": "assistant", "content": "开始", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "lookup_chip", "arguments": '{"query":"74HC191"}'}}]},
            {"role": "tool", "tool_call_id": "t1", "name": "lookup_chip", "content": '{"ok":true}'},
            {"role": "user", "content": "重置"},
            {"role": "assistant", "content": "已重置", "tool_calls": [{"id": "t2", "type": "function", "function": {"name": "get_netlist_state", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "t2", "name": "get_netlist_state", "content": '{"ok":true}'},
            {"role": "user", "content": "继续"},
            {"role": "assistant", "content": "推进中"},
        ]
        c1, info1 = app._compact_history_messages(
            hist,
            {},
            keep_tail=2,
            use_llm=False,
            sess=sess,
            initial_user_request=sess["initial_user_request"],
            compact_reason="degraded_thinking_recovery",
        )
        self.assertTrue(info1["compacted"])
        # Append more rounds and compact AGAIN!
        c1_more = c1 + [
            {"role": "assistant", "content": "接线1", "tool_calls": [{"id": "t3", "type": "function", "function": {"name": "get_netlist_state", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "t3", "name": "get_netlist_state", "content": '{"ok":true}'},
            {"role": "assistant", "content": "接线2", "tool_calls": [{"id": "t4", "type": "function", "function": {"name": "get_netlist_state", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "t4", "name": "get_netlist_state", "content": '{"ok":true}'},
        ]
        c2, info2 = app._compact_history_messages(
            c1_more,
            {},
            keep_tail=2,
            use_llm=False,
            sess=sess,
            initial_user_request=sess["initial_user_request"],
            compact_reason="degraded_thinking_recovery",
        )
        self.assertTrue(info2["compacted"])
        summary_msg = c2[0]["content"]
        self.assertEqual(summary_msg.count("[历史对话摘要]"), 1, summary_msg)
        self.assertEqual(summary_msg.count("【原始设计需求"), 1, summary_msg)
        self.assertNotIn("- 7；", summary_msg)
        self.assertNotIn("- 7\n", summary_msg)

    def test_r12_12_13_14_15_16_terminal_committer_and_non_regression(self):
        """R12-12/13/14/15/16: Incomplete delivery pauses instead of completed; loop_aborted persists pause msg; single short-thinking wiring works; telemetry keeps >32."""
        # R12-13: Incomplete delivery auto-recovers within bounds, then pauses (NOT completed!) if model still refuses to call tools
        sid_inc = "ut_r12_inc_" + uuid.uuid4().hex[:8]
        sess_inc = app._get_session(sid_inc)
        self.addCleanup(app._delete_session, sid_inc)
        replies_inc = [
            self._make_sse_response(
                reasoning="Add gate.",
                reasoning_tokens=80,
                tool_calls=[{
                    "index": 0,
                    "id": "p_inc",
                    "function": {
                        "name": "patch_netlist",
                        "arguments": json.dumps({
                            "title": "IncompleteDraft",
                            "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                        }),
                    },
                }],
            ),
        ] + [
            self._make_sse_response(content=f"已添加反相器，后续补完接线与仿真（第{k}次）。", reasoning="Still text.", reasoning_tokens=40)
            for k in range(8)
        ]
        run_inc, _ = self._run_worker(sess=sess_inc, user_message="设计反相器并出图", replies=replies_inc)
        self.assertEqual(run_inc["status"], "paused")
        self.assertEqual(sess_inc["turn_history"][-1]["stop_reason"], "incomplete_delivery")
        self.assertEqual(sess_inc["turn_history"][-1]["delivery_status"], "incomplete")
        self.assertEqual(sess_inc["turn_history"][-1]["auto_recoveries"], app.MAX_SAME_CAUSE_AUTO_RECOVERIES)
        self.assertEqual(sess_inc["messages"][-1]["role"], "assistant")
        self.assertIn("运行已暂停", sess_inc["messages"][-1]["content"])

        # R12-14: Persistent content loop_aborted -> bounded auto-recovery then deterministic pause with persisted pause message!
        sid_lp = "ut_r12_lp_" + uuid.uuid4().hex[:8]
        sess_lp = app._get_session(sid_lp)
        self.addCleanup(app._delete_session, sid_lp)
        cycle_txt = "让我再检查一下这个逻辑门引脚是不是接反了。" * 16
        replies_lp = [
            self._make_sse_response(content=cycle_txt, reasoning="", reasoning_tokens=1)
            for _ in range(8)
        ]
        run_lp, bodies_lp = self._run_worker(sess=sess_lp, user_message="继续", replies=replies_lp)
        self.assertEqual(run_lp["status"], "paused")
        self.assertEqual(len(bodies_lp), 2 * (1 + app.MAX_SAME_CAUSE_AUTO_RECOVERIES))
        self.assertEqual(sess_lp["turn_history"][-1]["stop_reason"], "loop_aborted")
        self.assertEqual(sess_lp["messages"][-1]["role"], "assistant")
        self.assertIn("运行已暂停", sess_lp["messages"][-1]["content"])

        # R12-15 + R12-16: Single empty-thinking mechanical wiring round is NOT falsely locked; normal Q&A completes cleanly
        sid_ok = "ut_r12_ok_" + uuid.uuid4().hex[:8]
        sess_ok = app._get_session(sid_ok)
        self.addCleanup(app._delete_session, sid_ok)
        replies_ok = [
            self._make_sse_response(
                content="快速补接反相器。",
                reasoning="",
                reasoning_tokens=1,
                tool_calls=[{
                    "index": 0,
                    "id": "p_ok",
                    "function": {
                        "name": "patch_netlist",
                        "arguments": json.dumps({
                            "title": "SingleShort",
                            "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                            "add_inputs": [{"name": "A", "kind": "signal"}],
                            "add_outputs": [{"name": "Y", "net": "Y"}],
                            "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
                        }),
                    },
                }],
            ),
            self._make_sse_response(content="请问是否需要继续仿真并出图？", reasoning="Ask confirm.", reasoning_tokens=60),
        ]
        run_ok, _ = self._run_worker(sess=sess_ok, user_message="先搭个反相器", replies=replies_ok)
        self.assertEqual(run_ok["status"], "completed")
        self.assertEqual(sess_ok["netlist_rev"], 1)
        self.assertEqual(sess_ok["agent_health"]["state"], "HEALTHY")

        # Telemetry retention > 32 (capped at 128)
        sess_ok["round_telemetry"] = [{"round": i} for i in range(60)]
        snap_tel = app._snapshot_session(sess_ok, mutate_seq=False)
        self.assertEqual(len(snap_tel["round_telemetry"]), 60)

    def test_r13_01_to_08_astra_p0_adversarial_counterexamples(self):
        """R13-01..08: Astra adversarial P0 counterexamples (inline simulate_netlist write guard, validate='sim' accounting, base_rev/inventory/title/state replay keys, mixed tool rounds)."""
        # R13-01 (R16 referee-only): EMPTY reasoning does NOT block legitimate inline simulate_netlist calls;
        # hard ERC/electrical checks still apply normally.
        sid1 = "ut_r13_inl_" + uuid.uuid4().hex[:8]
        sess1 = app._get_session(sid1)
        self.addCleanup(app._delete_session, sid1)
        app._execute_tool(
            "patch_netlist",
            {
                "title": "GoodDraft",
                "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                "add_inputs": [{"name": "A", "kind": "signal"}],
                "add_outputs": [{"name": "Y", "net": "Y"}],
                "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
            },
            sess1,
        )
        r1, _ = self._run_worker(
            sess=sess1,
            user_message="继续",
            replies=[
                self._make_sse_response(
                    reasoning="",
                    reasoning_tokens=1,
                    tool_calls=[{"index": 0, "id": "sim_ok", "function": {"name": "simulate_netlist", "arguments": json.dumps({"mode": "comb"})}}],
                ),
                self._make_sse_response(content="仿真已收敛，是否需要出图？", reasoning="", reasoning_tokens=1),
            ],
        )
        self.assertEqual(r1["status"], "completed")
        t1 = [m for m in sess1["messages"] if m.get("role") == "tool"][-1]
        self.assertNotIn("DEGRADED_THINKING_WRITE_PAUSED", t1["content"])

        # R13-02/03/04/05: patch_netlist(validate='sim') mutation accounting, STALE_REVISION fix retry, and title A->B->A!
        sid2 = "ut_r13_tx_" + uuid.uuid4().hex[:8]
        sess2 = app._get_session(sid2)
        self.addCleanup(app._delete_session, sid2)
        p_init = {
            "title": "PlanA",
            "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "add_inputs": [{"name": "A", "kind": "signal"}],
            "add_outputs": [{"name": "Y", "net": "Y"}],
            "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
            "validate": "sim",
        }
        p_stale = {"base_rev": 99, "title": "PlanB"}
        p_fixed = {"base_rev": 1, "title": "PlanB"}
        p_back_a = {"title": "PlanA"}
        r2, _ = self._run_worker(
            sess=sess2,
            user_message="搭建反相器",
            replies=[
                self._make_sse_response(reasoning="Build & sim.", reasoning_tokens=80, tool_calls=[{"index": 0, "id": "c1", "function": {"name": "patch_netlist", "arguments": json.dumps(p_init)}}]),
                self._make_sse_response(reasoning="Bad base_rev.", reasoning_tokens=60, tool_calls=[{"index": 0, "id": "c2", "function": {"name": "patch_netlist", "arguments": json.dumps(p_stale)}}]),
                self._make_sse_response(reasoning="Fixed base_rev -> MUST NOT hit DUPLICATE_FAILED_CALL!", reasoning_tokens=60, tool_calls=[{"index": 0, "id": "c3", "function": {"name": "patch_netlist", "arguments": json.dumps(p_fixed)}}]),
                self._make_sse_response(reasoning="Rename back to PlanA -> MUST NOT hit ALREADY_APPLIED!", reasoning_tokens=60, tool_calls=[{"index": 0, "id": "c4", "function": {"name": "patch_netlist", "arguments": json.dumps(p_back_a)}}]),
                self._make_sse_response(content="是否需要直接出图？", reasoning="Ask.", reasoning_tokens=40),
            ],
        )
        self.assertEqual(r2["status"], "completed")
        self.assertEqual(sess2["netlist_rev"], 3)
        self.assertEqual(sess2["draft_netlist"]["title"], "PlanA")
        tmsgs2 = [json.loads(m["content"]) for m in sess2["messages"] if m.get("role") == "tool"]
        self.assertEqual(tmsgs2[1].get("code"), "STALE_REVISION")
        self.assertTrue(tmsgs2[2].get("ok"), tmsgs2[2])
        self.assertTrue(tmsgs2[3].get("ok"), tmsgs2[3])
        self.assertNotEqual(tmsgs2[3].get("code"), "ALREADY_APPLIED")

        # R13-06 + R13-07: Inventory increase allows retry of synthesize_comb; same-rev sim updates get_netlist_state dependency!
        sid3 = "ut_r13_dep_" + uuid.uuid4().hex[:8]
        sess3 = app._get_session(sid3)
        self.addCleanup(app._delete_session, sid3)
        app._execute_tool(
            "patch_netlist",
            {
                "title": "InvDep",
                "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                "add_inputs": [{"name": "A", "kind": "signal"}],
                "add_outputs": [{"name": "Y", "net": "Y"}],
                "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
                "validate": "erc",
            },
            sess3,
        )
        self.assertEqual(sess3["spec_validated_rev"], -1)
        self.assertEqual(sess3["rendered_rev"], -1)
        r3, _ = self._run_worker(
            sess=sess3,
            user_message="检查状态并仿真出图",
            replies=[
                self._make_sse_response(reasoning="Read state before spec sim.", reasoning_tokens=60, tool_calls=[{"index": 0, "id": "g1", "function": {"name": "get_netlist_state", "arguments": "{}"}}]),
                self._make_sse_response(reasoning="Render schematic on same rev (updates rendered_rev -> 1).", reasoning_tokens=60, tool_calls=[{"index": 0, "id": "s1", "function": {"name": "render_schematic", "arguments": "{}"}}]),
                self._make_sse_response(reasoning="Re-read state after render (rendered_rev changed -> MUST NOT be DUPLICATE_READ!).", reasoning_tokens=60, tool_calls=[{"index": 0, "id": "g2", "function": {"name": "get_netlist_state", "arguments": "{}"}}]),
                self._make_sse_response(content="原理图已生成完毕。", reasoning="Done.", reasoning_tokens=40),
            ],
        )
        self.assertEqual(r3["status"], "completed")
        tmsgs3 = [json.loads(m["content"]) for m in sess3["messages"] if m.get("role") == "tool"]
        self.assertNotEqual(tmsgs3[2].get("code"), "DUPLICATE_READ")
        self.assertEqual(tmsgs3[2].get("rendered_rev"), 1)

        # R13-08: Mixed tool rounds (repeat lookup_chip + valid patch_netlist x2) MUST NOT false-pause on tool_replay_loop
        # AND replay_recovery_active MUST clear immediately after productive wiring!
        sid4 = "ut_r13_mix_" + uuid.uuid4().hex[:8]
        sess4 = app._get_session(sid4)
        self.addCleanup(app._delete_session, sid4)
        lk = '{"query":"74HC04"}'
        r4, bodies4 = self._run_worker(
            sess=sess4,
            user_message="搭建两个反相器",
            replies=[
                self._make_sse_response(reasoning="Lookup.", reasoning_tokens=60, tool_calls=[{"index": 0, "id": "m0", "function": {"name": "lookup_chip", "arguments": lk}}]),
                self._make_sse_response(
                    reasoning="Repeat lookup + add U1A.",
                    reasoning_tokens=60,
                    tool_calls=[
                        {"index": 0, "id": "m1a", "function": {"name": "lookup_chip", "arguments": lk}},
                        {"index": 1, "id": "m1b", "function": {"name": "patch_netlist", "arguments": json.dumps({"title": "Mix", "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}]})}},
                    ],
                ),
                self._make_sse_response(
                    reasoning="Repeat lookup 3rd time + add U1B (STILL productive -> MUST NOT pause!).",
                    reasoning_tokens=60,
                    tool_calls=[
                        {"index": 0, "id": "m2a", "function": {"name": "lookup_chip", "arguments": lk}},
                        {"index": 1, "id": "m2b", "function": {"name": "patch_netlist", "arguments": json.dumps({"add_components": [{"id": "U1B", "chip": "74HC04", "unit": "B"}]})}},
                    ],
                ),
                self._make_sse_response(content="是否需要继续连线？", reasoning="Ask.", reasoning_tokens=40),
            ],
        )
        self.assertEqual(r4["status"], "completed")
        self.assertEqual(sess4["netlist_rev"], 2)
        # Round 4 request after productive round 3 MUST NOT stay polluted with anti_loop presence_penalty!
        self.assertNotIn("presence_penalty", bodies4[3])

    def test_r13_09_to_16_delivery_health_compaction_and_telemetry(self):
        """R13-09..16: Cross-turn unrendered delivery, strict asks_user, premature_stop pause, episode high-effort, pure QA non-pollution, idempotent compaction preserving constraints, attempt telemetry & 128 persistence."""
        # R13-09 + R13-10: Cross-turn unrendered draft + user "继续" + plain text mentioning "库存/片数" or rhetorical "?"
        # MUST NOT graduate as completed + qa/needs_user!
        sid_ct = "ut_r13_ct_" + uuid.uuid4().hex[:8]
        sess_ct = app._get_session(sid_ct)
        self.addCleanup(app._delete_session, sid_ct)
        app._execute_tool(
            "patch_netlist",
            {"title": "Unrendered", "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}]},
            sess_ct,
        )
        r_ct, _ = self._run_worker(
            sess=sess_ct,
            user_message="继续",
            replies=[
                self._make_sse_response(content=f"当前库存充足，器件片数符合要求，为什么用74HC04？因为反相。电路设计已完成（{k}）。", reasoning="Done.", reasoning_tokens=50)
                for k in range(8)
            ],
        )
        self.assertEqual(r_ct["status"], "paused")
        self.assertEqual(sess_ct["turn_history"][-1]["stop_reason"], "incomplete_delivery")

        # R13-11: Exhausted premature_stop transitions auto-recover within bounds, then pause cleanly as premature_stop_exhausted (NOT completed!)
        sid_ps = "ut_r13_ps_" + uuid.uuid4().hex[:8]
        sess_ps = app._get_session(sid_ps)
        self.addCleanup(app._delete_session, sid_ps)
        r_ps, _ = self._run_worker(
            sess=sess_ps,
            user_message="帮我检查电路",
            replies=[
                self._make_sse_response(reasoning="Inspect.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "ps0", "function": {"name": "lookup_chip", "arguments": '{"query":"74HC00"}'}}]),
            ] + [
                self._make_sse_response(content="接下来检查电路。", reasoning="ok", reasoning_tokens=40)
                for _ in range(10)
            ],
        )
        self.assertEqual(r_ps["status"], "paused")
        self.assertEqual(sess_ps["turn_history"][-1]["stop_reason"], "premature_stop_exhausted")

        # R13-13: Pure QA with rtok=1 MUST NOT escalate engineering SUSPECT/RESTRICTED!
        sid_qa = "ut_r13_qa_" + uuid.uuid4().hex[:8]
        sess_qa = app._get_session(sid_qa)
        self.addCleanup(app._delete_session, sid_qa)
        for q in ("74HC00 有几个与非门？", "74HC04 有几个反相器？"):
            r_qa, _ = self._run_worker(
                sess=sess_qa,
                user_message=q,
                replies=[self._make_sse_response(content="74HC00 有 4 个二输入与非门。", reasoning="", reasoning_tokens=1)],
            )
            self.assertEqual(r_qa["status"], "completed")
        self.assertEqual(sess_qa["agent_health"]["state"], "HEALTHY")
        self.assertFalse(sess_qa["agent_health"]["degraded_recovery_active"])

        # R13-14: Repeated non-LLM compaction preserves BOTH prior constraints AND new follow-ups, keeps runtime facts unique,
        # and does NOT drop real user messages containing "[历史对话摘要]"!
        sid_c = "ut_r13_cmp_" + uuid.uuid4().hex[:8]
        sess_c = app._get_session(sid_c)
        self.addCleanup(app._delete_session, sid_c)
        sess_c["initial_user_request"] = "第一行设计目标\n第二行详细要求"
        h0 = [
            {"role": "user", "content": "第一行设计目标\n第二行详细要求", "turn_id": "t1"},
            {"role": "user", "content": "必须使用同步置数，禁止异步清零", "turn_id": "t2"},
            {"role": "assistant", "content": "了解", "tool_calls": [{"id": "a", "type": "function", "function": {"name": "get_netlist_state", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "a", "name": "get_netlist_state", "content": '{"ok":true}'},
            {"role": "user", "content": "[历史对话摘要]请解释这个标签", "turn_id": "t3"},
            {"role": "assistant", "content": "这是上下文压缩标记"},
        ]
        self.assertTrue(app._is_real_user_message(h0[4]))
        arts_a = {"netlist": {"title": "PlanA", "components": [{"id": "U1"}], "nets": []}}
        c1, _ = app._compact_history_messages(h0, arts_a, keep_tail=2, use_llm=False, sess=sess_c, initial_user_request=sess_c["initial_user_request"])
        c1_plus = c1 + [
            {"role": "user", "content": "再加一个LED指示", "turn_id": "t4"},
            {"role": "assistant", "content": "好的"},
            {"role": "user", "content": "继续", "turn_id": "t5"},
            {"role": "assistant", "content": "推进中"},
        ]
        arts_b = {"netlist": {"title": "PlanB", "components": [{"id": "U1"}, {"id": "U2"}], "nets": []}}
        c2, _ = app._compact_history_messages(c1_plus, arts_b, keep_tail=2, use_llm=False, sess=sess_c, initial_user_request=sess_c["initial_user_request"])
        txt2 = c2[0]["content"]
        self.assertIn("必须使用同步置数", txt2)
        self.assertIn("再加一个LED指示", txt2)
        self.assertEqual(txt2.count("当前最新网表："), 1, txt2)
        self.assertIn("PlanB", txt2)
        self.assertNotIn("PlanA", txt2)
        self.assertEqual(txt2.count("第二行详细要求"), 1, txt2)

        # R13-15 + R13-16: Telemetry 135 -> persist -> reload preserves exact latest 128 entries in order!
        sid_t = "ut_r13_tel_" + uuid.uuid4().hex[:8]
        sess_t = app._get_session(sid_t)
        self.addCleanup(app._delete_session, sid_t)
        sess_t["messages"] = [{"role": "user", "content": "测试遥测持久化", "turn_id": "t_tel"}]
        sess_t["round_telemetry"] = [{"round": i, "turn_id": "t_tel"} for i in range(1, 136)]
        snap_t = app._snapshot_session(sess_t)
        app._persist_session_snapshot(sid_t, snap_t)
        loaded_t = app._load_session_from_disk(sid_t)
        self.assertIsNotNone(loaded_t)
        self.assertEqual(len(loaded_t["round_telemetry"]), 128)
        self.assertEqual(loaded_t["round_telemetry"][0]["round"], 8)
        self.assertEqual(loaded_t["round_telemetry"][-1]["round"], 135)


class TestRound13SynthesisLivenessAndDiagnostics(unittest.TestCase):
    """Round-13 regressions covering Astra P0-01..06 & P1-01/03/05/07/11 (100% circuit-agnostic)."""

    def test_r13_strict_synth_spec_contract_and_dc_counts(self) -> None:
        """SYN-01..08: Reject ambiguous expr+active_level/domain/predicate, support per-output <=6 vars, report exact DC counts."""
        sid = "ut_r13_syn_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._execute_tool(
            "patch_netlist",
            {
                "title": "SynthContract",
                "add_inputs": [{"name": f"I{i}", "kind": "signal", "default": 0} for i in range(8)],
                "validate": "none",
            },
            sess,
        )
        rev0 = sess["netlist_rev"]

        # SYN-01: expr + active_level=0 MUST be rejected with AMBIGUOUS_OUTPUT_POLARITY (no silent ignore, no mutation!)
        r_amb, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"A": "I0", "B": "I1"},
                "outputs": [{"net": "Y_N", "expr": "A & B", "active_level": 0}],
            },
            sess,
        )
        self.assertFalse(r_amb["ok"])
        self.assertEqual(r_amb.get("code"), "AMBIGUOUS_OUTPUT_POLARITY")
        self.assertEqual(sess["netlist_rev"], rev0)

        # SYN-02: expr + predicate -> INVALID_SPEC
        r_both, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"A": "I0", "B": "I1"},
                "outputs": [{"net": "Y_B", "expr": "A & B", "predicate": {"op": "eq", "value": 3}}],
            },
            sess,
        )
        self.assertFalse(r_both["ok"])
        self.assertEqual(r_both.get("code"), "INVALID_SPEC")

        # SYN-05: expr + domain -> INVALID_SPEC (no silent ignore)
        r_dom, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"A": "I0", "B": "I1"},
                "outputs": [{"net": "Y_D", "expr": "A & B", "domain": {"min": 0, "max": 2}}],
            },
            sess,
        )
        self.assertFalse(r_dom["ok"])
        self.assertEqual(r_dom.get("code"), "INVALID_SPEC")

        # SYN-08: All states don't-care (via global dont_cares_expr) -> ALL_DONT_CARE_OUTPUT
        r_dc_all, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"A": "I0", "B": "I1"},
                "dont_cares_expr": "A | ~A",
                "outputs": [{"net": "Y_ALLDC", "expr": "A & B"}],
            },
            sess,
        )
        self.assertFalse(r_dc_all["ok"])
        self.assertEqual(r_dc_all.get("code"), "ALL_DONT_CARE_OUTPUT")

        # SYN-07 / P1-11: Partial don't-care reports exact enumerated=4, compared=3, dont_care=1, verified=3
        r_dc, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"A": "I0", "B": "I1"},
                "outputs": [
                    {
                        "net": "Y_PARTDC",
                        "bus": ["A", "B"],
                        "predicate": {"op": "eq", "value": 2},
                        "active_level": 0,
                        "domain": {"min": 0, "max": 2},
                        "use_outside_domain_as_dont_care": True,
                    }
                ],
                "validate": "erc",
            },
            sess,
        )
        self.assertTrue(r_dc["ok"], r_dc)
        self.assertEqual(r_dc["synthesized"]["enumerated_cases"], 4)
        self.assertEqual(r_dc["synthesized"]["compared_cases"], 3)
        self.assertEqual(r_dc["synthesized"]["dont_care_cases"], 1)
        self.assertEqual(r_dc["synthesized"]["verified_cases"], 3)

        # SYN-10 / P1-03: 8-signal input_map with two 4-input outputs succeeds; single 7-var output -> SUPPORT_LIMIT_EXCEEDED
        r_8ok, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {f"X{i}": f"I{i}" for i in range(8)},
                "outputs": [
                    {"net": "G_LO_N", "expr": "~(X0 & X1 & X2 & X3)"},
                    {"net": "G_HI_N", "expr": "~(X4 & X5 & X6 & X7)"},
                ],
                "validate": "erc",
            },
            sess,
        )
        self.assertTrue(r_8ok["ok"], r_8ok)
        self.assertEqual(len(r_8ok["synthesized"]["per_output_verification"]), 2)

        r_7bad, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {f"X{i}": f"I{i}" for i in range(7)},
                "outputs": [{"net": "TOO_WIDE", "expr": "X0 & X1 & X2 & X3 & X4 & X5 & X6"}],
            },
            sess,
        )
        self.assertFalse(r_7bad["ok"])
        self.assertEqual(r_7bad.get("code"), "SUPPORT_LIMIT_EXCEEDED")
        self.assertEqual(r_7bad.get("actual_support"), 7)

    def test_r13_liveness_recursive_reclaim_reuse_and_conservative_guards(self) -> None:
        """GC-01..10 & REUSE-01..03: Multi-hop dead-cone reclamation, SR-latch/open-drain/output protection, cross-call reuse."""
        import netlist_analysis as na_mod

        # Build netlist containing:
        # - Live 3-gate chain driving output Y_LIVE
        # - Dead 3-gate cone (D1A -> D2A -> D3A) whose package D2 can be completely freed
        # - Live SR latch loop (L1A <-> L1B) MUST be protected as combinational feedback loop
        # - Live open-drain gate (OD1A) MUST NOT be classified as dead pure totem gate
        nl = {
            "title": "LivenessFixture",
            "inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
            "outputs": [{"name": "Y_LIVE", "net": "Y_LIVE"}],
            "components": [
                {"id": "G1A", "chip": "74HC04", "unit": "A"},
                {"id": "G2A", "chip": "74HC00", "unit": "A"},
                {"id": "D1A", "chip": "74HC04", "unit": "A"},
                {"id": "D2A", "chip": "74HC20", "unit": "A"},
                {"id": "D3A", "chip": "74HC04", "unit": "B"},
                {"id": "L1A", "chip": "74HC00", "unit": "B"},
                {"id": "L1B", "chip": "74HC00", "unit": "C"},
                {"id": "OD1A", "chip": "74HC03", "unit": "A"},
            ],
            "nets": [
                {"name": "A", "nodes": ["A", "G1A.A", "D1A.A", "L1A.A", "OD1A.A"]},
                {"name": "B", "nodes": ["B", "G2A.B", "D2A.B", "D2A.C", "D2A.D", "L1B.B", "OD1A.B"]},
                {"name": "NA", "nodes": ["G1A.Y", "G2A.A"]},
                {"name": "Y_LIVE", "nodes": ["G2A.Y"]},
                {"name": "D_N1", "nodes": ["D1A.Y", "D2A.A"]},
                {"name": "D_N2", "nodes": ["D2A.Y", "D3A.A"]},
                {"name": "D_N3", "nodes": ["D3A.Y"]},
                {"name": "SR_Q", "nodes": ["L1A.Y", "L1B.A"]},
                {"name": "SR_QN", "nodes": ["L1B.Y", "L1A.B"]},
                {"name": "OD_OUT", "nodes": ["OD1A.Y"]},
            ],
        }
        rep = na_mod.analyze_liveness(nl)
        self.assertEqual(rep["dead_components"], ["D1A", "D2A", "D3A"])
        self.assertIn("74HC20", rep["reclaimable_packages"])
        self.assertEqual(rep["reclaimable_packages"]["74HC20"], ["D2"])
        for protected_id in ("G1A", "G2A", "L1A", "L1B", "OD1A"):
            self.assertNotIn(protected_id, rep["dead_components"])

        # Cross-call reuse & RECLAIMABLE_CAPACITY_AVAILABLE -> reclaim_dead_gates=True rescue!
        sid = "ut_r13_reclaim_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        # Tight inventory: ONLY 1x 74HC04 (6 units) and 1x 74HC20 (2 units); zero 74HC00/08/10/32/86
        sess["inventory_overrides"] = {
            "74HC04": 1, "74HC20": 1, "74HC00": 0, "74HC08": 0, "74HC10": 0, "74HC32": 0, "74HC86": 0,
        }
        app._execute_tool(
            "patch_netlist",
            {
                "title": "DeadGateRescue",
                "add_components": [{"id": "U1", "chip": "74HC191", "unit": "A"}],
                "add_inputs": [{"name": "CLK", "kind": "clock"}],
                "fanout": [{"source": "CLK", "targets": ["U1.CLK"]}],
                "tie_pins": {"GND": ["U1.CTEN_N", "U1.D_U", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                "validate": "none",
            },
            sess,
        )
        # First synth consumes 2x 74HC04 + 1x 74HC20 for U1.LOAD_N (~Q3 & ~Q2 & Q1 & ~Q0 -> mod 10)
        s1, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U1.Q3", "Q2": "U1.Q2", "Q1": "U1.Q1", "Q0": "U1.Q0"},
                "outputs": [{"net": "LD1_N", "expr": "~(Q3 & ~Q2 & Q1 & ~Q0)", "targets": ["U1.LOAD_N"]}],
                "validate": "erc",
                "auto_sim": False,
            },
            sess,
        )
        self.assertTrue(s1["ok"], s1)

        # Add 1 dead 74HC20 unit + 4 dead 74HC04 units so ALL 74HC04 (6/6) and 74HC20 (2/2) are exhausted!
        p_dead, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "SG1C", "chip": "74HC04", "unit": "C"},
                    {"id": "SG1D", "chip": "74HC04", "unit": "D"},
                    {"id": "SG1E", "chip": "74HC04", "unit": "E"},
                    {"id": "SG1F", "chip": "74HC04", "unit": "F"},
                    {"id": "SG2B", "chip": "74HC20", "unit": "B"},
                ],
                "connect": [
                    {"net": "U1_Q3", "nodes": ["SG1C.A", "SG1D.A", "SG1E.A", "SG1F.A"]},
                    {"net": "DEAD_N1", "nodes": ["SG1C.Y", "SG2B.A"]},
                    {"net": "DEAD_N2", "nodes": ["SG1D.Y", "SG2B.B"]},
                    {"net": "DEAD_N3", "nodes": ["SG1E.Y", "SG2B.C"]},
                    {"net": "DEAD_N4", "nodes": ["SG1F.Y", "SG2B.D"]},
                    {"net": "DEAD_OUT", "nodes": ["SG2B.Y"]},
                ],
                "validate": "erc",
                "auto_sim": False,
            },
            sess,
        )
        self.assertTrue(p_dead["ok"], p_dead)

        # Without reclaim_dead_gates: MUST return RECLAIMABLE_CAPACITY_AVAILABLE (NOT proven UNSAT!)
        s_blocked, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U1.Q3", "Q2": "U1.Q2", "Q1": "U1.Q1", "Q0": "U1.Q0"},
                "outputs": [{"net": "EQ9_N", "expr": "~(Q3 & ~Q2 & ~Q1 & Q0)"}],
                "validate": "erc",
                "auto_sim": False,
            },
            sess,
        )
        self.assertFalse(s_blocked["ok"])
        self.assertEqual(s_blocked.get("code"), "RECLAIMABLE_CAPACITY_AVAILABLE")
        self.assertEqual(s_blocked.get("proof_status"), "NOT_PROVEN")
        self.assertIn("SG2B", s_blocked.get("reclaimable_dead_gates") or [])

        # With reclaim_dead_gates=True (NO inventory increase!): reclaims dead gates, reuses existing ~Q2 inverter, succeeds!
        s_rescued, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U1.Q3", "Q2": "U1.Q2", "Q1": "U1.Q1", "Q0": "U1.Q0"},
                "outputs": [{"net": "EQ9_N", "expr": "~(Q3 & ~Q2 & ~Q1 & Q0)"}],
                "reclaim_dead_gates": True,
                "validate": "erc",
                "auto_sim": False,
            },
            sess,
        )
        self.assertTrue(s_rescued["ok"], s_rescued)
        self.assertIn("SG2B", s_rescued["synthesized"].get("reclaimed_dead_gates") or [])
        # Reused existing ~Q2 inverter from s1 so fewer gates needed!
        self.assertTrue(len(s_rescued["synthesized"].get("reused_signals") or []) >= 1, s_rescued["synthesized"])

    def test_r13_synth_base_rev_preview_precheck_and_fact_card_resources(self) -> None:
        """TX-01..05 & P0-06: base_rev guard, apply=false full structural precheck + progress=False, fact card live resources."""
        sid = "ut_r13_tx_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._execute_tool(
            "patch_netlist",
            {
                "title": "TxPrecheck",
                "add_components": [{"id": "U1", "chip": "74HC191", "unit": "A"}],
                "add_inputs": [{"name": "CLK", "kind": "clock"}],
                "fanout": [{"source": "CLK", "targets": ["U1.CLK"]}],
                "tie_pins": {"GND": ["U1.CTEN_N", "U1.D_U", "U1.D0", "U1.D1", "U1.D2", "U1.D3"], "VCC": ["U1.LOAD_N"]},
                "validate": "erc",
                "auto_sim": False,
            },
            sess,
        )
        cur_rev = sess["netlist_rev"]

        # TX-01: Stale base_rev rejected
        r_stale, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "base_rev": cur_rev + 99,
                "input_map": {"Q3": "U1.Q3", "Q0": "U1.Q0"},
                "outputs": [{"net": "T_N", "expr": "~(Q3 & Q0)"}],
            },
            sess,
        )
        self.assertFalse(r_stale["ok"])
        self.assertEqual(r_stale.get("code"), "STALE_REVISION")

        # TX-03: apply=false with nonexistent target pin MUST be rejected during preview!
        r_miss, _, m_miss = app._execute_tool(
            "synthesize_comb",
            {
                "base_rev": cur_rev,
                "input_map": {"Q3": "U1.Q3", "Q0": "U1.Q0"},
                "outputs": [{"net": "T_N", "expr": "~(Q3 & Q0)", "targets": ["MISSING.A"]}],
                "apply": False,
            },
            sess,
        )
        self.assertFalse(r_miss["ok"])
        self.assertFalse(m_miss["progress"])
        self.assertEqual(sess["netlist_rev"], cur_rev)

        # TX-04: apply=false targeting existing push-pull output U1.Q2 MUST be rejected during preview!
        r_drv, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "base_rev": cur_rev,
                "input_map": {"Q3": "U1.Q3", "Q0": "U1.Q0"},
                "outputs": [{"net": "T_N", "expr": "~(Q3 & Q0)", "targets": ["U1.Q2"]}],
                "apply": False,
            },
            sess,
        )
        self.assertFalse(r_drv["ok"])
        self.assertEqual(sess["netlist_rev"], cur_rev)

        # TX-05 & AG-02: Valid apply=false succeeds with structural_check, progress=False, and ZERO rev mutation
        r_prev, _, m_prev = app._execute_tool(
            "synthesize_comb",
            {
                "base_rev": cur_rev,
                "input_map": {"Q3": "U1.Q3", "Q0": "U1.Q0"},
                "outputs": [{"net": "T_N", "expr": "~(Q3 & Q0)", "targets": ["U1.LOAD_N"], "move_targets": True}],
                "apply": False,
            },
            sess,
        )
        self.assertTrue(r_prev["ok"], r_prev)
        self.assertFalse(r_prev.get("applied"))
        self.assertTrue(r_prev["structural_check"]["ok"])
        self.assertFalse(m_prev["progress"])
        self.assertEqual(sess["netlist_rev"], cur_rev)

        # P0-06: Fact card includes live gate resources grounded in backend truth
        card = app._build_deterministic_delivery_fact_card(sess)
        self.assertIn("当前全量可用资源", card)
        self.assertIn("未开时序/计数新片", card)

    def test_r13_cross_register_free_running_vs_cascaded_and_multi_clock_diagnostics(self) -> None:
        """SIM-01/03/07: Detect SYNCHRONOUS_FREE_RUNNING_GROUP with LCM; skip when cascaded or on different clock domains."""
        # 1) Same clock, two independent free-running 74HC161 counters (mod 4 and mod 3 via own LD_N) -> lcm=12
        nl_free = {
            "title": "FreeRunningPair",
            "inputs": [{"name": "CLK", "kind": "clock"}],
            "outputs": [],
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2", "chip": "74HC161", "unit": "A"},
                {"id": "G1A", "chip": "74HC00", "unit": "A"},
                {"id": "G2A", "chip": "74HC04", "unit": "A"},
            ],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK", "U2.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.ENP", "U1.ENT", "U2.CLR_N", "U2.ENP", "U2.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.D0", "U2.D1", "U2.D2", "U2.D3"]},
                {"name": "U1_Q0", "nodes": ["U1.Q0", "G1A.A"]},
                {"name": "U1_Q1", "nodes": ["U1.Q1", "G1A.B"]},
                {"name": "U1_LD_N", "nodes": ["G1A.Y", "U1.LD_N"]},
                {"name": "U2_Q1", "nodes": ["U2.Q1", "G2A.A"]},
                {"name": "U2_LD_N", "nodes": ["G2A.Y", "U2.LD_N"]},
            ],
        }
        sim_free = simulator.simulate_netlist(nl_free, mode="seq", cycles=24, reset_cycles=1)
        self.assertTrue(sim_free["ok"], sim_free)
        crf = (sim_free.get("event_diagnostics") or {}).get("cross_register_findings") or []
        self.assertTrue(any(f.get("code") == "SYNCHRONOUS_FREE_RUNNING_GROUP" for f in crf), crf)
        f0 = next(f for f in crf if f.get("code") == "SYNCHRONOUS_FREE_RUNNING_GROUP")
        self.assertEqual(f0["registers"], ["U1", "U2"])
        self.assertEqual(f0["independent_period_lcm"], 12)
        self.assertEqual(f0["observed_joint_period"], 12)

        # 2) Cascaded via U1.RCO -> U2.ENT: MUST NOT report SYNCHRONOUS_FREE_RUNNING_GROUP and MUST record depends_on_registers=['U1']
        nl_casc = {
            "title": "CascadedPair",
            "inputs": [{"name": "CLK", "kind": "clock"}],
            "outputs": [],
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2", "chip": "74HC161", "unit": "A"},
            ],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK", "U2.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT", "U2.CLR_N", "U2.LD_N", "U2.ENP"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.D0", "U2.D1", "U2.D2", "U2.D3"]},
                {"name": "C1", "nodes": ["U1.RCO", "U2.ENT"]},
            ],
        }
        sim_casc = simulator.simulate_netlist(nl_casc, mode="seq", cycles=40, reset_cycles=1)
        self.assertTrue(sim_casc["ok"], sim_casc)
        ev_c = sim_casc.get("event_diagnostics") or {}
        self.assertEqual(ev_c["registers"]["U2"].get("depends_on_registers"), ["U1"])
        self.assertFalse(ev_c.get("cross_register_findings"))

        # 3) Different clock domains (CLK vs U1.Q0 ripple): MUST NOT group as same-clock free-running!
        nl_mclk = {
            "title": "MultiClockPair",
            "inputs": [{"name": "CLK", "kind": "clock"}],
            "outputs": [],
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2", "chip": "74HC161", "unit": "A"},
            ],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "U1_Q0", "nodes": ["U1.Q0", "U2.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT", "U2.CLR_N", "U2.LD_N", "U2.ENP", "U2.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.D0", "U2.D1", "U2.D2", "U2.D3"]},
            ],
        }
        sim_mclk = simulator.simulate_netlist(nl_mclk, mode="seq", cycles=16, reset_cycles=1)
        self.assertTrue(sim_mclk["ok"], sim_mclk)
        ev_m = sim_mclk.get("event_diagnostics") or {}
        self.assertFalse(ev_m.get("cross_register_findings"))

    def test_r13_astra_p0_reuse_then_move_input_and_strict_types(self) -> None:
        """Astra P0-01 (reuse_then_move_input) & P0-02 (strict_transaction_types)."""
        # P0-01: Existing inverter U1A (NA = ~A). Synthesize W = ~A & B AND Z = ~B -> move U1A.A!
        # Final committed physical netlist MUST produce exact W = ~A & B (especially A=1,B=1 -> W=0)!
        sid = "ut_r13_p01_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._execute_tool(
            "patch_netlist",
            {
                "title": "ReuseMoveGuard",
                "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                "add_inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
                "add_outputs": [{"name": "W", "net": "W"}, {"name": "Z", "net": "Z"}],
                "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "NA", "nodes": ["U1A.Y"]}],
                "validate": "none",
            },
            sess,
        )
        r_prev, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"A": "A", "B": "B"},
                "outputs": [
                    {"net": "W", "expr": "~A & B"},
                    {"net": "Z", "expr": "~B", "targets": ["U1A.A"], "move_targets": True},
                ],
                "apply": False,
                "auto_sim": False,
            },
            sess,
        )
        self.assertTrue(r_prev["ok"], r_prev)
        self.assertNotIn("U1A", [x["comp_id"] for x in (r_prev.get("reused_signals") or [])])

        r_commit, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"A": "A", "B": "B"},
                "outputs": [
                    {"net": "W", "expr": "~A & B"},
                    {"net": "Z", "expr": "~B", "targets": ["U1A.A"], "move_targets": True},
                ],
                "apply": True,
                "auto_sim": False,
            },
            sess,
        )
        self.assertTrue(r_commit["ok"], r_commit)
        # Exhaustively simulate final physical draft netlist to prove W == (~A & B) for all 4 rows!
        sim_final = simulator.simulate_netlist(sess["draft_netlist"], mode="comb")
        self.assertTrue(sim_final["ok"], sim_final)
        for row in sim_final["truth_table"]:
            a_v = row["inputs"]["A"]
            b_v = row["inputs"]["B"]
            self.assertEqual(row["outputs"]["W"], (1 - a_v) & b_v, f"Mismatch at A={a_v}, B={b_v}: {row}")
            self.assertEqual(row["outputs"]["Z"], 1 - b_v, f"Mismatch at A={a_v}, B={b_v}: {row}")

        # P0-02: Strict boolean & integer type checks (string "false" & float 0.9 MUST be rejected with zero mutation!)
        sid2 = "ut_r13_p02_" + uuid.uuid4().hex[:8]
        sess2 = app._get_session(sid2)
        self.addCleanup(app._delete_session, sid2)
        app._execute_tool(
            "patch_netlist",
            {
                "title": "StrictTypes",
                "add_components": [{"id": "D1A", "chip": "74HC04", "unit": "A"}],
                "add_inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
                "connect": [{"net": "A", "nodes": ["A", "D1A.A"]}, {"net": "DEAD", "nodes": ["D1A.Y"]}],
                "validate": "none",
            },
            sess2,
        )
        rev_before = sess2["netlist_rev"]
        for bad_args in (
            {"input_map": {"A": "A", "B": "B"}, "outputs": [{"net": "Z", "expr": "~A & B"}], "apply": "false"},
            {"input_map": {"A": "A", "B": "B"}, "outputs": [{"net": "Z", "expr": "~A & B"}], "reclaim_dead_gates": "false"},
            {"input_map": {"A": "A", "B": "B"}, "outputs": [{"net": "Z", "expr": "~A & B"}], "base_rev": 0.9},
            {"input_map": {"A": "A", "B": "B"}, "outputs": [{"net": "Z", "expr": "~A & B", "move_targets": "false"}]},
        ):
            r_bad, _, _ = app._execute_tool("synthesize_comb", bad_args, sess2)
            self.assertFalse(r_bad["ok"], bad_args)
            self.assertEqual(r_bad.get("code"), "INVALID_PARAM_TYPE", r_bad)
            self.assertEqual(sess2["netlist_rev"], rev_before)
            self.assertEqual(len(sess2["draft_netlist"]["components"]), 1)

        r_pbad, _, _ = app._execute_tool("patch_netlist", {"dry_run": "false", "base_rev": rev_before}, sess2)
        self.assertFalse(r_pbad["ok"])
        self.assertEqual(r_pbad.get("code"), "INVALID_PARAM_TYPE")
        r_fbad, _, _ = app._execute_tool("patch_netlist", {"base_rev": float(rev_before)}, sess2)
        self.assertFalse(r_fbad["ok"])
        self.assertEqual(r_fbad.get("code"), "INVALID_PARAM_TYPE")

    def test_r13_astra_p1_unwired_source_preview_parity_and_deep_register_deps(self) -> None:
        """Astra P1-01 (unwired source anchor), P1-02 (preview/commit parity), P1-03 (deep 8/12-stage register dependency)."""
        # P1-01: Unwired source U1A.Y referenced in input_map MUST NOT be reclaimed when reclaim_dead_gates=True!
        sid = "ut_r13_p11_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        p_init, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "title": "UnwiredSource",
                "add_components": [
                    {"id": "U1A", "chip": "74HC04", "unit": "A"},
                    {"id": "D9B", "chip": "74HC04", "unit": "B"},
                ],
                "add_inputs": [{"name": "A", "kind": "signal"}],
                "connect": [{"net": "A", "nodes": ["A", "U1A.A", "D9B.A"]}, {"net": "DEAD9", "nodes": ["D9B.Y"]}],
                "validate": "none",
            },
            sess,
        )
        self.assertTrue(p_init["ok"], p_init)
        r_src, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"X": "U1A.Y"},
                "outputs": [{"net": "Z", "expr": "~X"}],
                "reclaim_dead_gates": True,
                "auto_sim": False,
            },
            sess,
        )
        self.assertTrue(r_src["ok"], r_src)
        self.assertIn("D9B", r_src["synthesized"].get("reclaimed_dead_gates") or [])
        cids_after = {c["id"] for c in sess["draft_netlist"]["components"]}
        self.assertIn("U1A", cids_after)
        self.assertNotIn("D9B", cids_after)

        # P1-02: Preview (apply=false) and commit (apply=true) MUST agree on incomplete drafts (floating unrelated pin)!
        sid2 = "ut_r13_p12_" + uuid.uuid4().hex[:8]
        sess2 = app._get_session(sid2)
        self.addCleanup(app._delete_session, sid2)
        app._execute_tool(
            "patch_netlist",
            {
                "title": "IncompleteParity",
                "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                "add_inputs": [{"name": "A", "kind": "signal"}],
                "validate": "none",
            },
            sess2,
        )
        r_pre, _, m_pre = app._execute_tool(
            "synthesize_comb",
            {"input_map": {"A": "A"}, "outputs": [{"net": "Z", "expr": "~A"}], "apply": False, "auto_sim": False},
            sess2,
        )
        self.assertTrue(r_pre["ok"], r_pre)
        self.assertTrue(r_pre.get("transaction_acceptable"))
        self.assertTrue(r_pre.get("would_apply"))
        self.assertFalse(r_pre.get("erc_ok"))
        self.assertEqual(r_pre.get("draft_status"), "incomplete")
        self.assertFalse(m_pre["progress"])

        r_com, _, _ = app._execute_tool(
            "synthesize_comb",
            {"input_map": {"A": "A"}, "outputs": [{"net": "Z", "expr": "~A"}], "apply": True, "auto_sim": False},
            sess2,
        )
        self.assertTrue(r_com["ok"], r_com)
        self.assertTrue(r_com.get("applied"))
        self.assertEqual(r_com.get("draft_status"), "incomplete")

        # P1-03: Deep 8-stage and 12-stage combinational chain U1.Q0 -> 74HC04 chain -> U2.SR MUST detect U1 dependency!
        for depth in (8, 12):
            comps = [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2", "chip": "74HC194", "unit": "A"},
            ]
            nets = [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK", "U2.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT", "U2.CLR_N", "U2.S0"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.S1", "U2.SL", "U2.D0", "U2.D1", "U2.D2", "U2.D3"]},
            ]
            units = ["A", "B", "C", "D", "E", "F"]
            prev_node = "U1.Q0"
            for idx in range(depth):
                pkg = f"I{(idx // 6) + 1}"
                u = units[idx % 6]
                cid = f"{pkg}{u}"
                comps.append({"id": cid, "chip": "74HC04", "unit": u})
                nets.append({"name": f"N_{idx}", "nodes": [prev_node, f"{cid}.A"]})
                prev_node = f"{cid}.Y"
            nets.append({"name": f"N_LAST", "nodes": [prev_node, "U2.SR"]})
            nl_deep = {
                "title": f"DeepDep_{depth}",
                "inputs": [{"name": "CLK", "kind": "clock"}],
                "outputs": [],
                "components": comps,
                "nets": nets,
            }
            sim_d = simulator.simulate_netlist(nl_deep, mode="seq", cycles=24, reset_cycles=1)
            self.assertTrue(sim_d["ok"], sim_d)
            ev_d = sim_d.get("event_diagnostics") or {}
            self.assertEqual(ev_d["registers"]["U2"].get("depends_on_registers"), ["U1"], f"depth={depth}: {ev_d}")
            self.assertFalse(ev_d.get("cross_register_findings"), f"depth={depth} falsely flagged: {ev_d}")

    def test_r13_astra_final_p0_anchor_rewire_feedback_loop_and_explicit_null(self) -> None:
        """Astra P0-N01 (INPUT_ANCHOR_REWIRED), P0-N02 (SYNTH_COMBINATIONAL_FEEDBACK), P0-N03 (explicit null rejection), P2-N04/N05."""
        # P0-N01: Same pin U1A.A as input_map anchor AND move_targets target MUST be rejected in both preview & commit!
        sid = "ut_r13_p0n1_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._execute_tool(
            "patch_netlist",
            {
                "title": "AnchorRewire",
                "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                "add_inputs": [{"name": "A", "kind": "signal"}, {"name": "B", "kind": "signal"}],
                "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "NA", "nodes": ["U1A.Y"]}],
                "validate": "none",
            },
            sess,
        )
        rev0 = sess["netlist_rev"]
        for apply_v in (False, True):
            r_ar, _, _ = app._execute_tool(
                "synthesize_comb",
                {
                    "input_map": {"X": "U1A.A", "B": "B"},
                    "outputs": [
                        {"net": "W", "expr": "~X"},
                        {"net": "Z", "expr": "~B", "targets": ["U1A.A"], "move_targets": True},
                    ],
                    "apply": apply_v,
                    "auto_sim": False,
                },
                sess,
            )
            self.assertFalse(r_ar["ok"], r_ar)
            self.assertEqual(r_ar.get("code"), "INPUT_ANCHOR_REWIRED", r_ar)
            self.assertEqual(sess["netlist_rev"], rev0)

        # P0-N02: Newly formed 2-inverter combinational feedback loop (U1A.Y -> new NOT -> U1A.A) MUST be rejected!
        for apply_v in (False, True):
            r_fb, _, _ = app._execute_tool(
                "synthesize_comb",
                {
                    "input_map": {"X": "U1A.Y"},
                    "outputs": [{"net": "Z", "expr": "~X", "targets": ["U1A.A"], "move_targets": True}],
                    "apply": apply_v,
                    "auto_sim": False,
                },
                sess,
            )
            self.assertFalse(r_fb["ok"], r_fb)
            self.assertEqual(r_fb.get("code"), "SYNTH_COMBINATIONAL_FEEDBACK", r_fb)
            self.assertEqual(sess["netlist_rev"], rev0)

        # P0-N03: Explicit JSON null (None) for apply / dry_run / base_rev / reclaim_dead_gates MUST be rejected with zero writes!
        for bad_patch in (
            {"add_inputs": [{"name": "C", "kind": "signal"}], "dry_run": None, "validate": "none"},
            {"add_inputs": [{"name": "C", "kind": "signal"}], "base_rev": None, "validate": "none"},
            {"add_inputs": [{"name": "C", "kind": "signal"}], "reset_draft": None, "validate": "none"},
        ):
            rp, _, _ = app._execute_tool("patch_netlist", bad_patch, sess)
            self.assertFalse(rp["ok"], rp)
            self.assertEqual(rp.get("code"), "INVALID_PARAM_TYPE", rp)
            self.assertEqual(sess["netlist_rev"], rev0)

        for bad_syn in (
            {"input_map": {"A": "A"}, "outputs": [{"net": "Y1", "expr": "~A"}], "apply": None},
            {"input_map": {"A": "A"}, "outputs": [{"net": "Y1", "expr": "~A"}], "base_rev": None},
            {"input_map": {"A": "A"}, "outputs": [{"net": "Y1", "expr": "~A"}], "reclaim_dead_gates": None},
            {"input_map": {"A": "A"}, "outputs": [{"net": "Y1", "expr": "~A"}], "auto_sim": None},
        ):
            rs, _, _ = app._execute_tool("synthesize_comb", bad_syn, sess)
            self.assertFalse(rs["ok"], rs)
            self.assertEqual(rs.get("code"), "INVALID_PARAM_TYPE", rs)
            self.assertEqual(sess["netlist_rev"], rev0)

        # P2-N04: Unified response contract fields on validate="none" commit vs dry_run
        r_save, _, _ = app._execute_tool(
            "patch_netlist",
            {"add_inputs": [{"name": "C", "kind": "signal"}], "validate": "none", "auto_sim": False},
            sess,
        )
        self.assertTrue(r_save["ok"])
        self.assertTrue(r_save.get("transaction_acceptable"))
        self.assertTrue(r_save.get("would_apply"))
        self.assertIn("erc_ok", r_save)
        self.assertIsNone(r_save["erc_ok"])

        # P2-N05: Registers with X/Z unknown states MUST NOT be grouped as confirmed SYNCHRONOUS_FREE_RUNNING_GROUP
        nl_xz = {
            "title": "XZDiag",
            "inputs": [{"name": "CLK", "kind": "clock"}],
            "outputs": [],
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2", "chip": "74HC161", "unit": "A"},
            ],
            "nets": [{"name": "CLK", "nodes": ["CLK", "U1.CLK", "U2.CLK"]}],
        }
        cn_xz = simulator._CompiledNetlist(nl_xz)
        ev_xz = {k: {"chip": "74HC161", "clock_edges": 6, "enabled_edges": 6, "visible_changes": 4} for k in ("U1", "U2")}
        diag_xz = {"registers": {"U1": {}, "U2": {}}}
        simulator._attach_cross_register_diagnostics(
            cn_xz,
            ev_xz,
            diag_xz,
            [{"regs": {"U1": a, "U2": b}} for a, b in zip(["0", "1", "X", "Z", "0", "1"], ["0", "1", "0", "1", "0", "1"])],
            None,
            has_varying_inputs=False,
        )
        self.assertFalse(diag_xz.get("cross_register_findings"), diag_xz)

    def test_r13_astra_final_p1_thinking_guard_and_pause_banner_hardening(self) -> None:
        """Astra P1-G01..04, P1-S01/03/05/06/07, P2-S02: ThinkingGuard precision & full pause-banner isolation."""
        import string

        # P1-G01: Single-char logic variables (A = Q0 AND Q1 AND Z...) MUST NOT false-trigger dual-word collapse!
        eq_text = "".join(
            f"{i} = Q0 AND Q1 AND {j}\n"
            for i, j in zip(string.ascii_uppercase, string.ascii_uppercase[::-1])
        )
        app.ThinkingRepetitionGuard().feed(eq_text, flush=True)

        # P1-G04: Alphabet-indexed channel checks (Channel A..H) MUST NOT false-trigger multi-passage self-check!
        body = (
            "Check the carry output of the counter before connecting it to the clock input of the next stage. "
            "Verify that the enable signal stays active and that the reset line is inactive during normal operation. "
        )
        chan_text = "".join(f"Channel {ch}: {body}\n" for ch in "ABCDEFGH")
        app.ThinkingRepetitionGuard().feed(chan_text, flush=True)

        # P1-G02: Meaningless numeric self-check counter ("Check 100..139") MUST be caught!
        check_loop = "".join(f"Check {i}: {body}\n" for i in range(100, 140))
        with self.assertRaises(app.GenerationLoopDetected) as ctx_chk:
            app.ThinkingRepetitionGuard().feed(check_loop, flush=True)
        self.assertEqual(ctx_chk.exception.channel, "thinking")

        # P1-G03: Enum row prefix MUST NOT shelter a real filler loop ("State 0: hmm wait " * 300)!
        with self.assertRaises(app.GenerationLoopDetected) as ctx_enum:
            app.ThinkingRepetitionGuard().feed("State 0: hmm wait " * 300, flush=True)
        self.assertEqual(ctx_enum.exception.channel, "thinking")

        # P1-S06: Zero-width chars & Markdown wrapping MUST be detected as runtime pause banners (normal prose NOT flagged)
        for wrapped in (
            "\u200b【运行已暂停 · loop_aborted】\n第 3 轮连续触发思考流复读熔断",
            "**【运行已暂停 · loop_aborted】**\n尚未生成有效电路草稿",
            "> 【运行已暂停 · degraded_thinking】\n已安全暂停",
        ):
            self.assertTrue(app._is_runtime_pause_banner(wrapped), wrapped)
        self.assertFalse(app._is_runtime_pause_banner("我们分析一下上次运行为何暂停：因为模型没有调用工具。"))

        # P1-S01 + P2-S02: Legacy polluted assistant pause banner stripped AND multimodal image user + plain user merged!
        orig_read = app._read_attachment_bytes
        try:
            app._read_attachment_bytes = lambda *_a, **_kw: b"fakeimg"
            san = app._sanitize_messages_for_llm(
                [
                    {"role": "user", "content": "看这张电路图", "attachments": [{"kind": "image", "mime": "image/png", "name": "c.png"}]},
                    {"role": "assistant", "content": "【运行已暂停 · loop_aborted】\n第 3 轮连续触发思考流复读熔断"},
                    {"role": "user", "content": "继续"},
                ],
                sid="mem",
                include_binary=True,
            )
            self.assertEqual(len(san), 1, san)
            self.assertEqual(san[0]["role"], "user")
            self.assertIsInstance(san[0]["content"], list)
            self.assertTrue(any(p.get("type") == "image_url" for p in san[0]["content"]))
            self.assertTrue(any(p.get("type") == "text" and "继续" in p.get("text", "") for p in san[0]["content"]))
        finally:
            app._read_attachment_bytes = orig_read

        # P1-S03: Compaction transcript MUST NOT re-introduce system_pause or legacy fake pause banners!
        c_hist, _ = app._compact_history_messages(
            [
                {"role": "user", "content": "设计12小时计时器", "turn_id": "t1"},
                {"role": "assistant", "content": "【运行已暂停 · loop_aborted】\n第 2 轮连续触发思考流复读熔断", "kind": "system_pause", "turn_id": "t1"},
                {"role": "user", "content": "继续", "turn_id": "t2"},
                {"role": "assistant", "content": "【运行已暂停 · loop_aborted】\n第 3 轮连续触发思考流复读熔断", "turn_id": "t2"},
                {"role": "user", "content": "开始搭核心计数器", "turn_id": "t3"},
                {"role": "assistant", "content": "好的，马上开始搭建", "turn_id": "t3"},
            ],
            {},
            keep_tail=2,
            use_llm=False,
        )
        self.assertFalse(any("【运行已暂停" in str(m.get("content") or "") for m in c_hist), c_hist)

        # P1-S05 + P1-S07: Imitated pause uses independent counter, tries bounded auto-recovery, and deterministically pauses when exhausted (never completed!)
        sid_ip = "ut_r13_imitate_" + uuid.uuid4().hex[:8]
        sess_ip = app._get_session(sid_ip)
        self.addCleanup(app._delete_session, sid_ip)
        r_ip, _ = TestRound12RuntimeControls._run_worker(
            self,
            sess=sess_ip,
            user_message="继续",
            replies=[
                TestRound12RuntimeControls._make_sse_response(content="", reasoning="empty 1", reasoning_tokens=20),
                TestRound12RuntimeControls._make_sse_response(content="", reasoning="empty 2", reasoning_tokens=20),
            ] + [
                TestRound12RuntimeControls._make_sse_response(content=f"**【运行已暂停 · loop_aborted】**\n第 {k} 轮连续触发思考流复读熔断", reasoning=f"fake {k}", reasoning_tokens=20)
                for k in range(1, 11)
            ],
        )
        self.assertEqual(r_ip["status"], "paused", r_ip)
        th_ip = sess_ip["turn_history"][-1]
        self.assertEqual(th_ip["stop_reason"], "imitated_pause", th_ip)
        self.assertEqual(th_ip["delivery_status"], "incomplete", th_ip)


class TestRound14ContractsAutoRecoveryAndResume(unittest.TestCase):
    """Round 14 P0/P1 regressions: mutation/verification split, full resource truth & shortage adjudication,
    bounded auto-continue, semantic churn, FSM quote/encoding normalization, observable-aware assertions,
    unknown-output & sequence-coverage gates, and consistent snapshot/SSE session resume."""

    def test_r14_p0_1_mutation_committed_vs_spec_fail_no_false_write_error(self) -> None:
        sid = "ut_r14_mut_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        # Step 1: Build simple inverter -> rev 1
        r1, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "title": "InvMut",
                "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                "add_inputs": [{"name": "A", "kind": "signal"}],
                "add_outputs": [{"name": "Y", "net": "Y"}],
                "connect": [
                    {"net": "A", "nodes": ["A", "U1A.A"]},
                    {"net": "Y", "nodes": ["U1A.Y"]},
                ],
            },
            sess,
        )
        self.assertTrue(r1["ok"])
        # Step 2: Fail a spec assertion deliberately -> creates SPEC_FAIL obligation
        s_fail, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "comb", "assertions": [{"type": "truth_table_expr", "output": "Y", "expr": "A"}]},
            sess,
        )
        self.assertFalse(s_fail["ok"])
        self.assertEqual(s_fail["validation_status"], "SPEC_FAIL")
        # Step 3A: Commit ERC-PASS mutation changing electrical topology while prior SPEC_FAIL obligation is still unresolved
        r2, _, meta2 = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [{"id": "U1B", "chip": "74HC04", "unit": "B"}],
                "add_outputs": [{"name": "Y2", "net": "Y2"}],
                "connect": [
                    {"net": "Y", "nodes": ["U1B.A"]},
                    {"net": "Y2", "nodes": ["U1B.Y"]},
                ],
            },
            sess,
        )
        self.assertTrue(r2["ok"], r2)
        self.assertTrue(r2["applied"], r2)
        self.assertEqual(r2["mutation"]["status"], "COMMITTED")
        self.assertFalse(r2["mutation"]["retry_same_request"])
        # P0-01: Unresolved prior obligation MUST keep validation_status=SPEC_FAIL & verification.ok=False even on new topology!
        self.assertEqual(r2["validation_status"], "SPEC_FAIL")
        self.assertFalse(r2["verification"]["ok"])
        self.assertFalse(r2["verification"]["delivery_allowed"])
        self.assertEqual(r2["verification"]["unresolved_obligations"], 1)
        self.assertEqual(app._get_validation_tier(sess), "SPEC_FAIL")
        self.assertTrue(meta2.get("netlist_changed"))
        # Step 3B: Commit ERC-PASS mutation whose auto-sim explicitly hits SPEC_FAIL (mirrors s_zdfy7z9r [90]->[91]!)
        r3, _, meta3 = app._execute_tool(
            "patch_netlist",
            {
                "title": "InvMutSpecFail",
                "assertions": [{"type": "truth_table_expr", "output": "Y", "expr": "A"}],
            },
            sess,
        )
        # Mutation MUST still report ok=True + COMMITTED + retry_same_request=False, while preserving SPEC_FAIL & delivery_allowed=False!
        self.assertTrue(r3["ok"], r3)
        self.assertTrue(r3["applied"], r3)
        self.assertEqual(r3["mutation"]["status"], "COMMITTED")
        self.assertFalse(r3["mutation"]["retry_same_request"])
        self.assertEqual(r3["validation_status"], "SPEC_FAIL")
        self.assertFalse(r3["verification"]["delivery_allowed"])
        self.assertEqual(r3["code"], "MUTATION_COMMITTED_VERIFICATION_PENDING")
        self.assertTrue(r3["verification"]["issue_error"])
        self.assertEqual(meta3["draft_status"], "spec_fail")
        # P1-02: Committed mutation with ASSERTION_BINDING_ERROR keeps complete status & diagnostics
        r4, _, meta4 = app._execute_tool(
            "patch_netlist",
            {
                "title": "InvMutBindErr",
                "assertions": [{"type": "truth_table_expr", "output": "NONEXISTENT_Z", "expr": "A"}],
            },
            sess,
        )
        self.assertTrue(r4["ok"], r4)
        self.assertEqual(r4["mutation"]["status"], "COMMITTED")
        self.assertEqual(r4["validation_status"], "ASSERTION_BINDING_ERROR")
        self.assertIsNone(r4["simulation_ok"])
        self.assertTrue(r4["verification"]["issue_error"])
        self.assertTrue(meta4.get("netlist_changed"))
        # P1-01: Non-auto-sim & NO_CHANGE mutations still expose stable mutation contract
        r5, _, _ = app._execute_tool("patch_netlist", {"auto_sim": False}, sess)
        self.assertTrue(r5["ok"])
        self.assertEqual(r5["mutation"]["status"], "NO_CHANGE")
        # Delivery gate MUST remain strictly enforced!
        ren_blk, _, _ = app._execute_tool("render_schematic", {}, sess)
        self.assertFalse(ren_blk["ok"])
        self.assertIn(ren_blk.get("code"), ("VALIDATION_REQUIRED", "SPEC_VALIDATION_FAILED", "UNRESOLVED_SPEC_OBLIGATIONS"))

    def test_r14_p0_2_authoritative_resource_truth_and_false_shortage_adjudication(self) -> None:
        sid = "ut_r14_res_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        # Place 2x 74HC161 (occupies all 2 default 74HC161 packages) + 1x 74HC191 (1 unopened left) + 1x 74HC00 unit A
        app._execute_tool(
            "patch_netlist",
            {
                "title": "ResourceCheck",
                "add_components": [
                    {"id": "U1", "chip": "74HC161", "unit": "A"},
                    {"id": "U2", "chip": "74HC161", "unit": "A"},
                    {"id": "U3", "chip": "74HC191", "unit": "A"},
                    {"id": "U4A", "chip": "74HC00", "unit": "A"},
                ],
            },
            sess,
        )
        eff_inv = app._effective_session_inventory(sess)
        rsum = app._build_resource_summary(sess["draft_netlist"], eff_inv)
        self.assertIn("74HC161", rsum["reconfigurable_placed_packages"])
        self.assertEqual(rsum["reconfigurable_placed_packages"]["74HC161"], ["U1", "U2"])
        acct_by_chip = {e["chip"]: e for e in rsum["package_accounting"]}
        self.assertEqual(acct_by_chip["74HC191"]["remaining"], 1)
        self.assertGreater(acct_by_chip["74HC74"]["remaining"], 0)
        # Compaction checkpoint banner MUST include unopened sequential & combinational packages, not just placed free units!
        banner = app._format_draft_checkpoint_banner(
            sess,
            sess["artifacts"],
            netlist_rev=sess["netlist_rev"],
            inventory_limits=eff_inv,
        )
        self.assertIn("未开时序/计数新片", banner)
        self.assertIn("74HC191×1", banner)
        self.assertIn("未开组合/门新片", banner)
        self.assertIn("原地改线重构", banner)
        # Fact-card MUST also list unopened sequential chips
        card = app._build_deterministic_delivery_fact_card(sess)
        self.assertIn("未开时序/计数新片", card)
        self.assertIn("74HC191×1", card)

        # False shortage claim by assistant MUST be intercepted by backend adjudicator and auto-continued!
        adj = app._adjudicate_shortage_claim(
            "74HC161 剩余 0 片，无法重构，且无备用计数器，门单元不足，请调高库存？",
            sess,
            inventory_blocked_this_turn=False,
        )
        self.assertEqual(adj["verdict"], "BLOCKER_CONTRADICTED")
        self.assertTrue(adj["reasons"])

        run_fs, _ = TestRound12RuntimeControls._run_worker(
            self,
            sess=sess,
            user_message="把分钟重构一下并告诉我下一步",
            replies=[
                TestRound12RuntimeControls._make_sse_response(
                    content="核心阻塞：74HC161 剩余 0 片，无备用计数器，请调高库存？",
                    reasoning="Claim shortage.",
                    reasoning_tokens=60,
                ),
                TestRound12RuntimeControls._make_sse_response(
                    content="好的，核对资源后我可以直接原地重构 U1/U2 并复用未开封 74HC191，请问先从哪部分开始？",
                    reasoning="Ack real resources.",
                    reasoning_tokens=60,
                ),
            ],
        )
        self.assertEqual(run_fs["status"], "completed")
        self.assertEqual(sess["turn_history"][-1]["auto_recoveries"], 1)
        rec_notices = [ev for _, name, ev in run_fs["events"] if name == "notice" and ev.get("kind") == "auto_recovery"]
        self.assertEqual(len(rec_notices), 1)
        self.assertEqual(rec_notices[0].get("cause"), "false_shortage_claim")

        # P0-02: 3 consecutive contradicted shortage claims MUST fail closed as paused/false_shortage_exhausted (NEVER completed/needs_user!)
        sid_fc = "ut_r14_fc_" + uuid.uuid4().hex[:8]
        sess_fc = app._get_session(sid_fc)
        self.addCleanup(app._delete_session, sid_fc)
        run_fc, _ = TestRound12RuntimeControls._run_worker(
            self,
            sess=sess_fc,
            user_message="设计计数电路",
            replies=[
                TestRound12RuntimeControls._make_sse_response(
                    content=f"核心阻塞：无备用计数器，请调高库存？（第{k}次）",
                    reasoning="Stubborn false shortage.",
                    reasoning_tokens=40,
                )
                for k in range(3)
            ],
        )
        self.assertEqual(run_fc["status"], "paused", run_fc)
        self.assertEqual(sess_fc["turn_history"][-1]["stop_reason"], "false_shortage_exhausted")
        self.assertEqual(sess_fc["turn_history"][-1]["delivery_status"], "incomplete")

        # P1-03: Family-specific genuine zero-stock shortage MUST NOT be contradicted by unrelated spare counters,
        # while false claim on a chip with remaining > 0 IS contradicted even after an unrelated inventory rejection!
        sid_fam = "ut_r14_fam_" + uuid.uuid4().hex[:8]
        sess_fam = app._get_session(sid_fam)
        self.addCleanup(app._delete_session, sid_fam)
        sess_fam["inventory_overrides"] = {"74HC48": 0, "SEG7_CC": 0, "74HC191": 1}
        self.assertEqual(
            app._adjudicate_shortage_claim("74HC48剩余0片，请调高库存？", sess_fam, inventory_blocked_this_turn=False)["verdict"],
            "BLOCKER_CONFIRMED",
        )
        self.assertEqual(
            app._adjudicate_shortage_claim("SEG7_CC库存不足，无法显示？", sess_fam, inventory_blocked_this_turn=False)["verdict"],
            "BLOCKER_CONFIRMED",
        )
        self.assertEqual(
            app._adjudicate_shortage_claim("74HC191剩余 0 片，库存不足，请调高库存？", sess_fam, inventory_blocked_this_turn=True)["verdict"],
            "BLOCKER_CONTRADICTED",
        )
        self.assertEqual(
            app._adjudicate_shortage_claim("没有计数器了，能补货吗？", sess_fam, inventory_blocked_this_turn=False)["verdict"],
            "BLOCKER_CONTRADICTED",
        )

    def test_r14_p0_3_auto_recovery_continues_and_semantic_churn_triggers(self) -> None:
        # Part 1: Recoverable loop_aborted auto-continues in the SAME run & turn_id and completes cleanly!
        sid = "ut_r14_rec_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        loop_txt = "让我再核对一遍这里是不是漏了反相。" * 16
        run_r, _ = TestRound12RuntimeControls._run_worker(
            self,
            sess=sess,
            user_message="帮我设计一个反相器电路",
            replies=[
                TestRound12RuntimeControls._make_sse_response(content=loop_txt, reasoning="", reasoning_tokens=1),
                TestRound12RuntimeControls._make_sse_response(content=loop_txt, reasoning="", reasoning_tokens=1),
                TestRound12RuntimeControls._make_sse_response(content="已恢复，请问输入端口命名为 A 可以吗？", reasoning="Recovered cleanly.", reasoning_tokens=50),
            ],
        )
        self.assertEqual(run_r["status"], "completed", run_r)
        self.assertEqual(sess["turn_history"][-1]["auto_recoveries"], 1)
        self.assertTrue(any(ev.get("kind") == "auto_recovery" for _, name, ev in run_r["events"] if name == "notice"))

        # Part 2: Semantic churn without quality gain (5 ERC-PASS revs with zero spec improvement) triggers semantic_thrashing auto-recovery!
        sid2 = "ut_r14_churn_" + uuid.uuid4().hex[:8]
        sess2 = app._get_session(sid2)
        self.addCleanup(app._delete_session, sid2)
        # First create an ERC-PASS inverter at rev 1, then apply 5 harmless label/desc/net-rename churn patches
        churn_replies = [
            TestRound12RuntimeControls._make_sse_response(
                reasoning="Build base inverter.",
                reasoning_tokens=60,
                tool_calls=[{
                    "index": 0,
                    "id": "c0",
                    "function": {
                        "name": "patch_netlist",
                        "arguments": json.dumps({
                            "title": "ChurnBase",
                            "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                            "add_inputs": [{"name": "A", "kind": "signal"}],
                            "add_outputs": [{"name": "Y", "net": "Y"}],
                            "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
                        }),
                    },
                }],
            )
        ]
        for k in range(1, app.SEMANTIC_CHURN_LIMIT + 1):
            churn_replies.append(
                TestRound12RuntimeControls._make_sse_response(
                    reasoning=f"Minor churn {k}.",
                    reasoning_tokens=60,
                    tool_calls=[{
                        "index": 0,
                        "id": f"c{k}",
                        "function": {
                            "name": "patch_netlist",
                            "arguments": json.dumps({"title": f"ChurnBase_{k}", "description": f"edit {k}"}),
                        },
                    }],
                )
            )
        churn_replies.append(
            TestRound12RuntimeControls._make_sse_response(
                content="已停止微调，请问需要直接出图吗？",
                reasoning="Ask user after churn recovery.",
                reasoning_tokens=50,
            )
        )
        run_ch, _ = TestRound12RuntimeControls._run_worker(self, sess=sess2, user_message="搭建反相器", replies=churn_replies)
        self.assertEqual(run_ch["status"], "completed", run_ch)
        # R16 referee-only: semantic churn emits a non-blocking UI info hint instead of forcing compaction/recovery!
        ch_notices = [ev.get("message", "") for _, nm, ev in run_ch["events"] if nm == "notice" and isinstance(ev, dict)]
        self.assertTrue(any("验收指标暂未提升" in m for m in ch_notices), ch_notices)
        self.assertEqual(sess2["turn_history"][-1].get("auto_recoveries", 0), 0)

        # Part 3 (P0-03): 6 individual placements + 5 incremental wiring repairs MUST trigger ZERO semantic_thrashing recoveries!
        sid3 = "ut_r14_repair_" + uuid.uuid4().hex[:8]
        sess3 = app._get_session(sid3)
        self.addCleanup(app._delete_session, sid3)
        repair_replies = []
        units = ["A", "B", "C", "D", "E", "F"]
        for idx_u, u in enumerate(units):
            p_add = {"add_components": [{"id": f"U1{u}", "chip": "74HC04", "unit": u}]}
            if idx_u == 0:
                p_add["title"] = "SixInvRepair"
                p_add["add_inputs"] = [{"name": "A", "kind": "signal"}]
                p_add["connect"] = [{"net": "A", "nodes": ["A"]}]
            repair_replies.append(
                TestRound12RuntimeControls._make_sse_response(
                    reasoning=f"Place U1{u}.",
                    reasoning_tokens=40,
                    tool_calls=[{"index": 0, "id": f"pl_{u}", "function": {"name": "patch_netlist", "arguments": json.dumps(p_add)}}],
                )
            )
        for u in units[:5]:
            repair_replies.append(
                TestRound12RuntimeControls._make_sse_response(
                    reasoning=f"Wire U1{u}.A.",
                    reasoning_tokens=40,
                    tool_calls=[{
                        "index": 0,
                        "id": f"wr_{u}",
                        "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "A", "nodes": [f"U1{u}.A"]}]})},
                    }],
                )
            )
        repair_replies.append(
            TestRound12RuntimeControls._make_sse_response(
                content="已接好前 5 个反相器输入，请问继续接最后一个吗？",
                reasoning="Ask user.",
                reasoning_tokens=40,
            )
        )
        run_rep, _ = TestRound12RuntimeControls._run_worker(self, sess=sess3, user_message="搭建6反相器", replies=repair_replies)
        self.assertEqual(run_rep["status"], "completed", run_rep)
        self.assertEqual(sess3["turn_history"][-1]["auto_recoveries"], 0, sess3["turn_history"][-1])

    def test_r14_p0_4_snapshot_view_watermark_and_frontend_resume_guards(self) -> None:
        sid = "ut_r14_snap_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        sess["run_lock"].acquire()
        with patch.object(threading.Thread, "start"):
            run = app._launch_background_run(
                sess=sess,
                user_message="测试切回无跳变",
                turn_attachments=[],
                reasoning_effort="auto",
                theme="light",
                auto_save=False,
            )
        self.addCleanup(app._RUNS.pop, run["id"], None)
        self.addCleanup(sess["run_lock"].release)
        # Simulate live events appended atomically via _apply_event_to_run_view
        with run["cond"]:
            for ev_name, payload in [
                ("round_start", {"round": 1, "turn_id": run["turn_id"], "stage": "plan", "auto": True, "budget": 4096}),
                ("thinking", {"delta": "分析架构", "turn_id": run["turn_id"]}),
                ("tool_start", {"id": "tc1", "name": "lookup_chip", "arguments": {"query": "74HC00"}, "turn_id": run["turn_id"]}),
                ("tool_result", {"id": "tc1", "name": "lookup_chip", "ok": True, "summary": "OK", "result_preview": {"ok": True}, "turn_id": run["turn_id"]}),
                ("round_end", {"round": 1, "status": "completed", "turn_id": run["turn_id"]}),
                ("compaction", {"compacted": True, "summary": "mid-turn summary", "turn_id": run["turn_id"]}),
                ("round_start", {"round": 2, "turn_id": run["turn_id"], "stage": "wiring", "auto": True, "budget": 3072}),
                ("thinking", {"delta": "正在接线...", "turn_id": run["turn_id"]}),
                ("artifact", {"netlist_rev": 2, "erc": {"ok": True}}),
                ("notice", {"level": "info", "kind": "auto_recovery", "message": "自动恢复 1/4", "turn_id": run["turn_id"]}),
            ]:
                seq = len(run["events"]) + 1
                run["events"].append((seq, ev_name, payload))
                app._apply_event_to_run_view(run, ev_name, payload)
        summary = app._serialize_run_summary(run)
        self.assertEqual(summary["snapshot_seq"], 10)
        self.assertEqual(summary["last_seq"], 10)
        view = summary["view"]
        self.assertEqual(len(view["items"]), 3)  # round 1, compaction, round 2 (in-flight)
        self.assertEqual(view["items"][0]["status"], "completed")
        self.assertEqual(view["items"][1]["kind"], "compaction")
        self.assertEqual(view["items"][2]["status"], "running")
        self.assertEqual(view["items"][2]["thinking"], "正在接线...")
        self.assertEqual(len(view["notices"]), 1)
        self.assertEqual((view.get("latest_artifact") or {}).get("netlist_rev"), 2)
        # P1-09: Execute actual Node.js DOM probe verifying identical node order between live and snapshot+tail hydration!
        js_probe = r"""
const vm = require('vm'), fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8').split('\n');
let nodes = [];
function el() {
  const e = { style:{}, dataset:{}, classList:{ add(){}, remove(){}, toggle(){}, contains(){ return false; } },
    children:[], appendChild(a){ this.children.push(a); }, append(...a){ this.children.push(...a); },
    setAttribute(){}, addEventListener(){}, querySelector(){ return el(); }, querySelectorAll(){ return []; },
    remove(){}, appendData(){} };
  nodes.push(e);
  return e;
}
const rsIdx = src.findIndex(l => l.includes('class RoundSegments'));
const rsEnd = src.findIndex((l, i) => i > rsIdx && l.includes('const STAGE_LABELS_ZH'));
const bIdx = src.findIndex(l => l.includes('function createAssistantBubble('));
const bEnd = src.findIndex((l, i) => i > bIdx && l.includes('// ---------- Image & File Attachments'));
const code = src.slice(rsIdx - 1, rsEnd).join('\n') + '\n' + src.slice(bIdx, bEnd).join('\n');
function runCase(hydrated) {
  nodes = [];
  const ctx = {
    document: { createElement: el, createTextNode: el },
    $: () => el(),
    stripStrayToolMarkers: x => String(x || ''),
    classifyRoundProse: () => 'transition',
    formatDuration: () => '1s',
    formatStageTitle: () => '规划',
    renderThinkTokenPillsHtml: () => '',
    renderMarkdown: x => String(x || ''),
    renderTurnMetaHtml: () => '',
    escHtml: x => String(x || ''),
    updateJumpBottomVisibility: () => {},
    scrollChatBottom: () => {},
    updateTelemetry: () => {},
    createUserBubbleEl: el,
    createCompactionDivider: el,
    setTimeout: () => 0,
    clearTimeout: () => {},
  };
  const script = `(() => { ${code}
    const b = createAssistantBubble({ deferMount: true });
    const tool = { id: 'c1', name: 'lookup_chip', arguments: {} };
    if (${hydrated}) {
      b.hydrateFromSnapshot({
        turn_id: 't1',
        items: [{ kind: 'round', round: 1, thinking: 'abc', status: 'running', committed_content: 'note', tools: [tool] }]
      });
    } else {
      b.onRoundStart({ round: 1, turn_id: 't1' });
      b.appendThinking('abc');
      b.onContentCommit({ content: 'note' });
      b.startTool(tool);
    }
    b.finishTool({ id: 'c1', name: 'lookup_chip', ok: true, summary: 'OK' });
    b.onRoundEnd({ round: 1, status: 'completed' });
    b.finish({ rounds: 1 });
  })()`;
  vm.runInNewContext(script, ctx);
  return nodes.map(n => n.className).filter(c => c && /step-think-item|step-note|tool-batch( |$)|tool-card/.test(c));
}
const live = runCase(false), hyd = runCase(true);
if (JSON.stringify(live) !== JSON.stringify(hyd)) {
  console.error('MISMATCH', live, hyd);
  process.exit(1);
}
console.log('DOM_EQUIV_OK', JSON.stringify(live));
"""
        node_res = subprocess.run(
            ["node", "-e", js_probe, str(PROJECT_ROOT / "web" / "index.html")],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(node_res.returncode, 0, node_res.stderr + node_res.stdout)
        self.assertIn("DOM_EQUIV_OK", node_res.stdout)
        # Mid-turn compaction stamps turn_id for frontend deduplication
        comp_hist, _ = app._compact_history_messages(
            [
                {"role": "user", "content": "设计电路"},
                {"role": "assistant", "content": "查引脚"},
                {"role": "user", "content": "继续"},
                {"role": "assistant", "content": "搭线"},
                {"role": "user", "content": "下一步"},
            ],
            {},
            keep_tail=2,
            use_llm=False,
            turn_id="t_active123",
        )
        self.assertEqual(comp_hist[0].get("turn_id"), "t_active123")
        # Static guard on web/index.html resume & navigation race fixes
        html_src = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        for token in ("hydrateFromSnapshot", "snapshot_seq", "navGen", "sessionFetchAbort", "isActiveTurnCompaction"):
            self.assertIn(token, html_src)

    def test_r14_p0_5_fsm_normalization_observable_assertions_and_unknown_outputs(self) -> None:
        lv = app._import_logic_verifier()
        # 1) Double-quoted FSM initial_state normalized with warning
        r_q = lv.check_fsm_transitions(
            {"000": "001", "001": "000"},
            initial_state='"000"',
        )
        self.assertTrue(r_q["ok"])
        self.assertEqual(r_q["initial_state"], "000")
        self.assertTrue(r_q.get("warnings"))
        # 2) Mixed binary vs decimal encoding raises STATE_ENCODING_MISMATCH; duplicate normalized key rejected (P2-04)
        with self.assertRaises(lv.ExprError) as ctx:
            lv.check_fsm_transitions({"0": "1", "1": "0"}, initial_state="000")
        self.assertIn("STATE_ENCODING_MISMATCH", str(ctx.exception))
        with self.assertRaises(lv.ExprError) as ctx_dup:
            lv.check_fsm_transitions({"0": "1", '"0"': "1", "1": "0"}, initial_state="0")
        self.assertIn("STATE_ENCODING_MISMATCH", str(ctx_dup.exception))
        # P1-07: Sequence extraction precision (rejects physical units, accepts 4+ bit Chinese/English sequences including constant patterns)
        self.assertEqual(app._extract_required_output_sequences("输出 1000000 Hz 时钟信号"), [])
        self.assertEqual(app._extract_required_output_sequences("输出序列 1010"), ["1010"])
        self.assertEqual(app._extract_required_output_sequences("输出序列 0000"), ["0000"])
        self.assertEqual(app._extract_required_output_sequences("output sequence 1111"), ["1111"])
        self.assertEqual(app._extract_required_output_sequences("design output sequence 010101"), ["010101"])
        # 3) Observable-aware precheck & get_netlist_state exclude display_sequence when no SEG7 exists
        sid = "ut_r14_obs_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        sess["initial_user_request"] = "设计序列发生器，循环输出 01100011 序列"
        app._sync_task_checklist(sess, sess["initial_user_request"])
        self.assertTrue(sess["task_requirements"].get("requires_output_sequence"))
        app._execute_tool(
            "patch_netlist",
            {
                "title": "SeqCounter",
                "add_components": [{"id": "U1", "chip": "74HC161", "unit": "A"}],
                "add_inputs": [{"name": "CLK", "kind": "clock"}],
                "add_outputs": [{"name": "Y", "net": "Q0"}],
                "connect": [
                    {"net": "CLK", "nodes": ["CLK", "U1.CLK"]},
                    {"net": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT"]},
                    {"net": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                    {"net": "Q0", "nodes": ["U1.Q0"]},
                ],
            },
            sess,
        )
        st, _, _ = app._execute_tool("get_netlist_state", {}, sess)
        self.assertNotIn("display_sequence", st["supported_assertions"])
        self.assertIn("output_sequence", st["supported_assertions"])
        bad_disp = lv.precheck_spec_assertions(
            sess["draft_netlist"],
            [{"type": "display_sequence", "expected": ["0110"]}],
        )
        self.assertFalse(bad_disp["ok"])
        self.assertIn("output_sequence", bad_disp["errors"][0]["error"])
        self.assertNotIn("display_sequence", bad_disp["supported_assertions"])
        # 4) Period-only assertion AND SIM_ONLY render on a binary-sequence requirement MUST fail with SPEC_COVERAGE_INCOMPLETE (P0-04)
        s_cov, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "seq", "cycles": 20, "assertions": [{"type": "period", "expected": 16}]},
            sess,
        )
        self.assertEqual(s_cov["validation_status"], "SPEC_FAIL")
        self.assertEqual(s_cov.get("code"), "SPEC_COVERAGE_INCOMPLETE")
        # Unrelated truth_table_expr on an inverter CANNOT satisfy sequence requirement 010101!
        sid_seq = "ut_r14_seqbp_" + uuid.uuid4().hex[:8]
        sess_seq = app._get_session(sid_seq)
        self.addCleanup(app._delete_session, sid_seq)
        sess_seq["initial_user_request"] = "设计输出序列 010101 的电路"
        app._sync_task_checklist(sess_seq, sess_seq["initial_user_request"])
        app._execute_tool(
            "patch_netlist",
            {
                "title": "InvSeqBypass",
                "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                "add_inputs": [{"name": "A", "kind": "signal"}],
                "add_outputs": [{"name": "Y", "net": "Y"}],
                "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
            },
            sess_seq,
        )
        # Render without verifying 010101 MUST be blocked by render_schematic!
        r_bp_ren, _, _ = app._execute_tool("render_schematic", {}, sess_seq)
        self.assertFalse(r_bp_ren["ok"])
        self.assertEqual(r_bp_ren.get("code"), "SPEC_COVERAGE_INCOMPLETE")
        # Unrelated truth_table_expr MUST NOT earn SPEC_PASS for sequence requirement!
        s_tt_bp, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "comb", "assertions": [{"type": "truth_table_expr", "output": "Y", "expr": "~A"}]},
            sess_seq,
        )
        self.assertEqual(s_tt_bp["validation_status"], "SPEC_FAIL")
        self.assertEqual(s_tt_bp.get("code"), "SPEC_COVERAGE_INCOMPLETE")
        # P0-04: Register state_sequence MUST NOT satisfy a temporal binary output_sequence requirement!
        sid_ss = "ut_r14_ssbp_" + uuid.uuid4().hex[:8]
        sess_ss = app._get_session(sid_ss)
        self.addCleanup(app._delete_session, sid_ss)
        sess_ss["initial_user_request"] = "设计输出序列 1100 的序列发生器"
        app._sync_task_checklist(sess_ss, sess_ss["initial_user_request"])
        app._execute_tool(
            "patch_netlist",
            {
                "title": "StateSeqBypass",
                "add_components": [{"id": "U1", "chip": "74HC161", "unit": "A"}],
                "add_inputs": [{"name": "CLK", "kind": "clock"}],
                "add_outputs": [{"name": "Y", "net": "Q0"}],
                "connect": [
                    {"net": "CLK", "nodes": ["CLK", "U1.CLK"]},
                    {"net": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT"]},
                    {"net": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                    {"net": "Q0", "nodes": ["U1.Q0"]},
                ],
            },
            sess_ss,
        )
        s_ss_bp, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "mode": "seq",
                "cycles": 20,
                "assertions": [{"type": "state_sequence", "expected": [format(i, "04b") for i in range(16)]}],
            },
            sess_ss,
        )
        self.assertEqual(s_ss_bp["validation_status"], "SPEC_FAIL")
        self.assertEqual(s_ss_bp.get("code"), "SPEC_COVERAGE_INCOMPLETE")
        r_ss_ren, _, _ = app._execute_tool("render_schematic", {}, sess_ss)
        self.assertFalse(r_ss_ren["ok"])
        self.assertIn(r_ss_ren.get("code"), ("SPEC_COVERAGE_INCOMPLETE", "VALIDATION_REQUIRED", "UNRESOLVED_SPEC_OBLIGATIONS"))
        # 5) Persistent all-X output detection helper catches both multi-sample & single-sample X (P1-06)
        self.assertEqual(app._extract_all_unknown_outputs({"sequences": {"Q0": "0101", "RS_Q": "XXXXXXXX", "S1": "X"}}), ["RS_Q", "S1"])


class TestRound15DisplaySpecObligationsAndCompaction(unittest.TestCase):
    """Round 15: counter_spec & at_ticks display_sequence, obligation deadlock/coalescing + anti-cheat,
    readonly replay ledger reset on compaction/soft-fold, and concise auto_recovery notices."""

    def test_r15_01_counter_spec_and_at_ticks_precheck_and_eval(self):
        lv = app._import_logic_verifier()
        nl_mod10 = TestRound11ObservablesAcceptanceAndSpeed._make_mod10_with_seg7()

        # Precheck rejects malformed counter_spec & at_ticks (incl. P0-03 degenerate step & P2-01 edge cases)
        bad_cases = [
            [{"type": "display_sequence", "counter_spec": {"fields": []}}],
            [{"type": "display_sequence", "counter_spec": {"fields": [{"min": 5, "max": 5, "width": 1}]}}],
            [{"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 2}]}}],  # width 2 != 1 display
            [{"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 12, "width": 1}]}}],  # width 1 < len("12")
            [{"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1}], "direction": "sideways"}}],
            [{"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1}], "direction": False}}],  # P2-01
            [{"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1}], "step": 10}}],  # P0-03 degenerate step
            [{"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1}], "ticks": 1}}],
            [{"type": "display_sequence", "at_ticks": {}}],
            [{"type": "display_sequence", "at_ticks": {"-1": "0"}}],
            [{"type": "display_sequence", "at_ticks": {"0": "0", "00": "0"}}],
            [{"type": "display_sequence", "at_ticks": {"9" * 5000: "0"}}],  # P2-01 huge digit key (no uncaught ValueError!)
            [{"type": "display_sequence", "at_ticks": {"0": "0"}, "offset": 1}],
            [{"type": "display_sequence", "displays": ["SEG1", "seg1"], "decimal_only": True}],  # P2-01 dup display IDs
        ]
        for bc in bad_cases:
            pc = lv.precheck_spec_assertions(nl_mod10, bc)
            self.assertFalse(pc["ok"], f"Expected precheck failure for {bc}, got {pc}")

        # Pure generator checks: mixed-radix up (00:00..11:59..00:00), 1-based (01:00..12:59), down, step=2, hex
        cs_12h, err = lv._parse_display_counter_spec(
            {"fields": [{"min": 0, "max": 11, "width": 2}, {"min": 0, "max": 59, "width": 2}], "direction": "up"},
            display_count=4,
        )
        self.assertIsNone(err)
        seq_721 = lv._generate_counter_spec_sequence(cs_12h, 721)
        self.assertEqual(seq_721[0], "0000")
        self.assertEqual(seq_721[59], "0059")
        self.assertEqual(seq_721[60], "0100")
        self.assertEqual(seq_721[479], "0759")
        self.assertEqual(seq_721[480], "0800")
        self.assertEqual(seq_721[719], "1159")
        self.assertEqual(seq_721[720], "0000")

        cs_1to12, err = lv._parse_display_counter_spec(
            {"fields": [{"min": 1, "max": 12, "width": 2, "start": 1}, {"min": 0, "max": 59, "width": 2}]},
            display_count=4,
        )
        self.assertIsNone(err)
        seq_1to12 = lv._generate_counter_spec_sequence(cs_1to12, 721)
        self.assertEqual((seq_1to12[0], seq_1to12[719], seq_1to12[720]), ("0100", "1259", "0100"))

        cs_down, err = lv._parse_display_counter_spec(
            {"fields": [{"min": 0, "max": 11, "width": 2, "start": 1}, {"min": 0, "max": 59, "width": 2, "start": 0}], "direction": "down"},
            display_count=4,
        )
        self.assertIsNone(err)
        self.assertEqual(lv._generate_counter_spec_sequence(cs_down, 3), ["0100", "0059", "0058"])

        cs_hex, err = lv._parse_display_counter_spec(
            {"fields": [{"min": 0, "max": 15, "width": 1, "base": 16, "start": 14}], "step": 2},
            display_count=1,
        )
        self.assertIsNone(err)
        self.assertEqual(lv._generate_counter_spec_sequence(cs_hex, 3), ["E", "0", "2"])

        # Synthetic 4-digit clock sim mimicking bug at tick 480 (07:59 -> 10:00): counter_spec pinpoints tick 480 immediately!
        buggy_seq = list(seq_721)
        for t in range(480, 720):
            buggy_seq[t] = "10" + buggy_seq[t][2:]
        fake_sim = {
            "mode": "sequential",
            "states": [
                {"observables": {"displays": {"D1": s[0], "D2": s[1], "D3": s[2], "D4": s[3]}}}
                for s in buggy_seq
            ],
            "observables": {
                "has_displays": True,
                "display_order": ["D1", "D2", "D3", "D4"],
                "display_sequence": buggy_seq,
                "displays": {d: {"decimal_ticks": len(buggy_seq)} for d in ("D1", "D2", "D3", "D4")},
            },
        }
        ev_bug = lv.evaluate_spec_assertions(
            fake_sim,
            [{"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 11, "width": 2}, {"min": 0, "max": 59, "width": 2}]}}],
        )
        self.assertEqual(ev_bug["status"], "SPEC_FAIL")
        self.assertEqual(ev_bug["first_failure"]["counterexample"]["tick"], 480)
        self.assertEqual(ev_bug["first_failure"]["counterexample"]["expected"], "0800")
        self.assertEqual(ev_bug["first_failure"]["counterexample"]["actual"], "1000")

        # Real mod-10 SEG7 simulation: counter_spec PASS (has_expected_sequence=True) & at_ticks PASS (has_expected_sequence=False)
        sim_mod10 = simulator.simulate_netlist(nl_mod10, cycles=14, reset_cycles=1)
        ev_ok = lv.evaluate_spec_assertions(
            sim_mod10,
            [
                {"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1}]}},
                {"type": "display_sequence", "at_ticks": {"0": "0", "9": "9", "10": "0"}},
            ],
        )
        self.assertEqual(ev_ok["status"], "SPEC_PASS", ev_ok)
        self.assertTrue(ev_ok["results"][0]["has_expected_sequence"])
        self.assertTrue(ev_ok["results"][0]["covers_all_displays"])
        self.assertGreaterEqual(ev_ok["results"][0]["checked_ticks"], 14)
        self.assertFalse(ev_ok["results"][1]["has_expected_sequence"])
        self.assertEqual(ev_ok["results"][1]["checked_ticks"], 3)

        # at_ticks beyond actual length -> INCONCLUSIVE
        ev_inc = lv.evaluate_spec_assertions(sim_mod10, [{"type": "display_sequence", "at_ticks": {"99": "0"}}])
        self.assertEqual(ev_inc["results"][0]["status"], "INCONCLUSIVE")

    def test_r15_02_display_obligation_deadlock_coalescing_and_anticheat(self):
        nl_mod10 = TestRound11ObservablesAcceptanceAndSpeed._make_mod10_with_seg7()
        sid = "ut_r15_obl_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)

        # 1) Fail a typo display_sequence on a working mod-10 circuit -> 1 obligation
        r_f1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_mod10, "cycles": 14, "assertions": [{"type": "display_sequence", "expected": ["0", "1", "9"]}]},
            sess,
        )
        self.assertFalse(r_f1["ok"])
        self.assertEqual(len(sess["session_failed_obligations"]), 1)

        # 2) Fail a second shorter typo on the same display scope -> coalesces in BOTH session_failed_obligations AND failed_spec_assertions (P1-03)!
        r_f2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_mod10, "cycles": 14, "assertions": [{"type": "display_sequence", "expected": ["0", "8"]}]},
            sess,
        )
        self.assertFalse(r_f2["ok"])
        self.assertEqual(len(sess["session_failed_obligations"]), 1)
        self.assertEqual(sess["session_failed_obligations"][0]["min_expected_ticks"], 3)
        fp_m10 = app._canonical_netlist_fp(sess["draft_netlist"])
        self.assertEqual(len(sess["failed_spec_assertions"].get(fp_m10) or []), 1)

        # 3) Anti-cheat: decimal_only, 1-tick expected, sparse at_ticks, and nonzero offset=1 (P0-02) MUST ALL remain blocked!
        for weak_a in (
            [{"type": "display_sequence", "decimal_only": True}],
            [{"type": "display_sequence", "expected": ["0"]}],
            [{"type": "display_sequence", "at_ticks": {"0": "0", "1": "1"}}],
            [{"type": "display_sequence", "offset": 1, "expected": [str(i % 10) for i in range(1, 11)]}],  # P0-02
        ):
            r_w, _, _ = app._execute_tool("simulate_netlist", {"cycles": 14, "assertions": weak_a}, sess)
            self.assertFalse(r_w["ok"], f"Weak/offset assertion {weak_a} must NOT clear failed display_sequence!")
            self.assertEqual(r_w["validation_status"], "SPEC_FAIL")

        # 4) Genuine full-period counter_spec PASSES on the SAME elec_fp, clears obligations, and unlocks render_schematic!
        r_pass, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 14,
                "assertions": [
                    {"type": "period", "expected": 10},
                    {"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1}]}},
                ],
            },
            sess,
        )
        self.assertTrue(r_pass["ok"], r_pass)
        self.assertEqual(r_pass["validation_status"], "SPEC_PASS")
        self.assertEqual(sess["session_failed_obligations"], [])
        r_ren, _, _ = app._execute_tool("render_schematic", {}, sess)
        self.assertTrue(r_ren["ok"], r_ren)

        # 5) P0-01 + P0-03 + P2-03: Build a genuine mod-2 counter (real cycle_info.period == 2!) and verify NONE of
        #    implicit counter_spec / at_ticks:{"9":"9"} / reg_range(0,9) can be bypassed by shrinking period to 2
        #    (even with 2-tick ["0","1"] OR 10-tick ["0","1"]*5)!
        nl_real_mod2 = {
            "title": "RealMod2Seg7",
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "G1A", "chip": "74HC04", "unit": "A"},
                {"id": "D1", "chip": "74HC48", "unit": "A"},
                {"id": "SEG1", "chip": "SEG7_CC", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock"}],
            "outputs": [],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "Q0", "nodes": ["U1.Q0", "D1.A", "G1A.A"]},
                {"name": "U1_LD_N", "nodes": ["G1A.Y", "U1.LD_N"]},
                {"name": "SEG_a", "nodes": ["D1.a", "SEG1.a"]},
                {"name": "SEG_b", "nodes": ["D1.b", "SEG1.b"]},
                {"name": "SEG_c", "nodes": ["D1.c", "SEG1.c"]},
                {"name": "SEG_d", "nodes": ["D1.d", "SEG1.d"]},
                {"name": "SEG_e", "nodes": ["D1.e", "SEG1.e"]},
                {"name": "SEG_f", "nodes": ["D1.f", "SEG1.f"]},
                {"name": "SEG_g", "nodes": ["D1.g", "SEG1.g"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.ENP", "U1.ENT", "D1.LT_N", "D1.RBI_N"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "D1.B", "D1.C", "D1.D", "SEG1.COM"]},
            ],
        }
        sim_m2_check = simulator.simulate_netlist(nl_real_mod2, cycles=14, reset_cycles=1)
        self.assertEqual((sim_m2_check.get("cycle_info") or {}).get("period"), 2)

        for label, failing_assert in (
            ("implicit_counter_spec", [{"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1}], "start": 1, "direction": "down"}}]),
            ("sparse_at_ticks_9", [{"type": "display_sequence", "at_ticks": {"9": "8"}}]),
            ("reg_range_0_9", [{"type": "reg_range", "reg": "U1", "min": 0, "max": 12}]),
        ):
            sid_p0 = f"ut_r15_p0_{label}_" + uuid.uuid4().hex[:6]
            sess_p0 = app._get_session(sid_p0)
            self.addCleanup(app._delete_session, sid_p0)
            # Adjust implicit counter_spec field start properly
            if label == "implicit_counter_spec":
                failing_assert = [{"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1, "start": 1}], "direction": "down"}}]
            r_init, _, _ = app._execute_tool("simulate_netlist", {"netlist": nl_mod10, "cycles": 14, "assertions": failing_assert}, sess_p0)
            self.assertFalse(r_init["ok"], f"{label} expected initial fail")
            # Try 2-tick ["0","1"] on real period-2 circuit -> MUST be blocked!
            r_sh2, _, _ = app._execute_tool("simulate_netlist", {"netlist": nl_real_mod2, "cycles": 14, "assertions": [{"type": "display_sequence", "expected": ["0", "1"]}]}, sess_p0)
            self.assertFalse(r_sh2["ok"], f"{label}: 2-tick shrink MUST be blocked")
            self.assertEqual(r_sh2.get("code"), "SPEC_CONTRACT_DRIFT")
            # Even 10-tick ["0","1"]*5 on period-2 circuit has distinct=2 < 10 -> MUST stay blocked for counter_spec & reg_range!
            if label in ("implicit_counter_spec", "reg_range_0_9"):
                r_sh10, _, _ = app._execute_tool("simulate_netlist", {"netlist": nl_real_mod2, "cycles": 14, "assertions": [{"type": "display_sequence", "expected": ["0", "1"] * 5}]}, sess_p0)
                self.assertFalse(r_sh10["ok"], f"{label}: low-diversity 10-tick MUST be blocked")
                self.assertEqual(r_sh10.get("code"), "SPEC_CONTRACT_DRIFT")

        # 6) P1-02: Strict decimal_only=True failure CANNOT be cleared by expected + allow_non_decimal=True!
        nl_mod12 = TestRound11ObservablesAcceptanceAndSpeed._make_mod10_with_seg7(limit_to_12=True)
        sid_nd = "ut_r15_nd_" + uuid.uuid4().hex[:8]
        sess_nd = app._get_session(sid_nd)
        self.addCleanup(app._delete_session, sid_nd)
        r_nd1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_mod12, "cycles": 14, "assertions": [{"type": "display_sequence", "decimal_only": True}]},
            sess_nd,
        )
        self.assertFalse(r_nd1["ok"])
        sim_m12 = simulator.simulate_netlist(nl_mod12, cycles=14, reset_cycles=1)
        m12_seq = list((sim_m12.get("observables") or {}).get("display_sequence") or [])[:12]
        r_nd2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_mod12, "cycles": 14, "assertions": [{"type": "display_sequence", "expected": m12_seq, "allow_non_decimal": True}]},
            sess_nd,
        )
        self.assertFalse(r_nd2["ok"], "Strict decimal_only obligation must NOT be relaxed by allow_non_decimal=True!")
        self.assertEqual(r_nd2["validation_status"], "SPEC_FAIL")

        # 7) P1-01: Combinational 1-sample SEG7 typo CAN be corrected cleanly (no 2-tick deadlock)!
        nl_comb_seg = {
            "title": "CombSeg1",
            "components": [
                {"id": "D1", "chip": "74HC48", "unit": "A"},
                {"id": "SEG1", "chip": "SEG7_CC", "unit": "A"},
            ],
            "inputs": [{"name": "A", "kind": "signal"}],
            "outputs": [],
            "nets": [
                {"name": "A", "nodes": ["A", "D1.A"]},
                {"name": "SEG_a", "nodes": ["D1.a", "SEG1.a"]},
                {"name": "SEG_b", "nodes": ["D1.b", "SEG1.b"]},
                {"name": "SEG_c", "nodes": ["D1.c", "SEG1.c"]},
                {"name": "SEG_d", "nodes": ["D1.d", "SEG1.d"]},
                {"name": "SEG_e", "nodes": ["D1.e", "SEG1.e"]},
                {"name": "SEG_f", "nodes": ["D1.f", "SEG1.f"]},
                {"name": "SEG_g", "nodes": ["D1.g", "SEG1.g"]},
                {"name": "VCC", "nodes": ["VCC", "D1.LT_N", "D1.RBI_N"]},
                {"name": "GND", "nodes": ["GND", "D1.B", "D1.C", "D1.D", "SEG1.COM"]},
            ],
        }
        sid_cb = "ut_r15_cb_" + uuid.uuid4().hex[:8]
        sess_cb = app._get_session(sid_cb)
        self.addCleanup(app._delete_session, sid_cb)
        r_cb1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_comb_seg, "mode": "comb", "vectors": [{"A": 0}], "assertions": [{"type": "display_sequence", "expected": ["9"]}]},
            sess_cb,
        )
        self.assertFalse(r_cb1["ok"])
        r_cb2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "comb", "vectors": [{"A": 0}], "assertions": [{"type": "display_sequence", "expected": ["0"]}]},
            sess_cb,
        )
        self.assertTrue(r_cb2["ok"], r_cb2)
        self.assertEqual(sess_cb["session_failed_obligations"], [])

        # 8) P1-01: Partial-display subset typo CAN be corrected by subset full-period counter_spec without clearing unrelated broader obligations!
        fake_2disp_sim = {
            "mode": "sequential",
            "cycle_info": {"period": 10},
            "states": [
                {"phase": "run", "observables": {"displays": {"D1": str(i % 10), "D2": str((i + 1) % 10)}}}
                for i in range(14)
            ],
            "observables": {
                "has_displays": True,
                "display_order": ["D1", "D2"],
                "display_sequence": [f"{i % 10}{(i + 1) % 10}" for i in range(14)],
                "display_samples": [{"D1": str(i % 10), "D2": str((i + 1) % 10)} for i in range(14)],
                "displays": {"D1": {"decimal_ticks": 14}, "D2": {"decimal_ticks": 14}},
            },
        }
        lv = app._import_logic_verifier()
        subset_pass = lv.evaluate_spec_assertions(
            fake_2disp_sim,
            [{"type": "display_sequence", "displays": ["D1"], "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1}]}}],
        )
        self.assertEqual(subset_pass["status"], "SPEC_PASS")
        ob_sub = {
            "sig": '{"displays": ["D1"], "expected": ["0", "9"], "type": "display_sequence"}',
            "type": "display_sequence",
            "assertion": {"type": "display_sequence", "displays": ["D1"], "expected": ["0", "9"]},
            "min_cycles": 14,
            "min_expected_ticks": 2,
            "min_distinct_values": 2,
        }
        ok_sub, _, _ = app._assertion_covers_obligation(
            ob_sub,
            [{"type": "display_sequence", "displays": ["D1"], "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1}]}}],
            set(),
            full_external_equiv=False,
            spec_check=subset_pass,
            sim_res=fake_2disp_sim,
        )
        self.assertTrue(ok_sub)
        # Subset pass MUST NOT satisfy an all-display obligation!
        ob_all = {
            "sig": '{"expected": ["01", "99"], "type": "display_sequence"}',
            "type": "display_sequence",
            "assertion": {"type": "display_sequence", "expected": ["01", "99"]},
            "min_cycles": 14,
            "min_expected_ticks": 2,
            "min_distinct_values": 2,
        }
        ok_all, _, _ = app._assertion_covers_obligation(
            ob_all,
            [{"type": "display_sequence", "displays": ["D1"], "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1}]}}],
            set(),
            full_external_equiv=False,
            spec_check=subset_pass,
            sim_res=fake_2disp_sim,
        )
        self.assertFalse(ok_all)

    def test_r15_03_compaction_clears_readonly_replay_and_concise_notice(self):
        """Compaction inside auto-recovery clears readonly_replay_ledger so post-compaction get_netlist_state
        is NOT blocked with DUPLICATE_READ, and auto_recovery notices omit verbose defensive text."""
        sid = "ut_r15_ro_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        # Seed a draft so get_netlist_state works
        app._execute_tool(
            "patch_netlist",
            {
                "title": "CompRO",
                "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                "add_inputs": [{"name": "A", "kind": "signal"}],
                "add_outputs": [{"name": "Y", "net": "Y"}],
                "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
            },
            sess,
        )
        # R17 Dependency-aware DUPLICATE_READ firewall:
        # R1 get_netlist_state -> R2 intervening lookup_chip (unchanged state) -> R3 get_netlist_state (DUPLICATE_READ!)
        # -> R4 patch_netlist (real mutation, rev bumps) -> R5 get_netlist_state (dependency changed -> MUST return fresh nets!)
        replies = [
            TestRound12RuntimeControls._make_sse_response(
                reasoning="Read netlist state 1.",
                reasoning_tokens=40,
                tool_calls=[{"index": 0, "id": "c1", "function": {"name": "get_netlist_state", "arguments": '{"include_nets": true}'}}],
            ),
            TestRound12RuntimeControls._make_sse_response(
                reasoning="Check chip info in between.",
                reasoning_tokens=40,
                tool_calls=[{"index": 0, "id": "c2", "function": {"name": "lookup_chip", "arguments": '{"query": "74HC04"}'}}],
            ),
            TestRound12RuntimeControls._make_sse_response(
                reasoning="Re-read unchanged netlist state 3 after intervening lookup -> DUPLICATE_READ.",
                reasoning_tokens=40,
                tool_calls=[{"index": 0, "id": "c3", "function": {"name": "get_netlist_state", "arguments": '{"include_nets": true}'}}],
            ),
            TestRound12RuntimeControls._make_sse_response(
                reasoning="Mutate netlist by adding U1B.",
                reasoning_tokens=40,
                tool_calls=[{"index": 0, "id": "c4", "function": {"name": "patch_netlist", "arguments": json.dumps({"add_components": [{"id": "U1B", "chip": "74HC04", "unit": "B"}]})}}],
            ),
            TestRound12RuntimeControls._make_sse_response(
                reasoning="Re-read netlist state 5 after real mutation -> MUST return fresh nets!",
                reasoning_tokens=40,
                tool_calls=[{"index": 0, "id": "c5", "function": {"name": "get_netlist_state", "arguments": '{"include_nets": true}'}}],
            ),
            TestRound12RuntimeControls._make_sse_response(
                content="已完成网表状态复查（仅查看）。",
                reasoning="Done checking netlist.",
                reasoning_tokens=30,
            ),
        ]
        run_obj, sent_payloads = TestRound12RuntimeControls._run_worker(
            self,
            sess=sess,
            user_message="请查看当前网表结构",
            replies=replies,
        )

        # Inspect tool messages delivered to the LLM:
        # Round 3 (sent_payloads[3]) saw dependency-aware DUPLICATE_READ; Round 5 (after rev change) MUST see fresh nets!
        self.assertGreaterEqual(len(sent_payloads), 6, len(sent_payloads))
        def _last_tool_json(payload: dict) -> dict:
            for m in reversed(payload.get("messages") or []):
                if m.get("role") == "tool":
                    return json.loads(m["content"])
            raise AssertionError("No tool message in payload")
        r3_tool = _last_tool_json(sent_payloads[3])
        self.assertEqual(r3_tool.get("code"), "DUPLICATE_READ")
        self.assertEqual(r3_tool.get("ref_round"), 1)
        r5_tool = _last_tool_json(sent_payloads[5])
        self.assertNotEqual(r5_tool.get("code"), "DUPLICATE_READ", r5_tool)
        self.assertTrue(r5_tool.get("ok"))
        self.assertIn("nets", r5_tool)

        # P2-02: Verify _fold_old_tool_history preserves get_netlist_state/lookup_chip verbatim (no "_folded": true)
        # while folding bulky non-preserved tool results (>800 chars)!
        sample_hist = [
            {"role": "user", "content": "hi"},
            {"role": "tool", "name": "get_netlist_state", "content": json.dumps({"ok": True, "nets": ["N" * 1000]})},
            {"role": "tool", "name": "simulate_netlist", "content": json.dumps({"ok": True, "blob": "X" * 1200})},
            {"role": "assistant", "content": "ok"},
        ]
        folded_h = app._fold_old_tool_history(sample_hist, explicit_cutoff_idx=3)
        self.assertNotIn('"_folded": true', folded_h[1]["content"])
        self.assertIn('"_folded": true', folded_h[2]["content"])


class TestRound16RefereeOnlyAndErgonomics(unittest.TestCase):
    """Round 16: Referee-only runtime (no prose wiping, negation-aware shortage adjudication, no no_progress forced pause/compaction,
    no EMPTY checkpoint compaction), verify_logic predicate shorthand, and period obligation coalescing."""

    def test_r16_01_shortage_adjudication_negation_and_never_wipes_prose(self):
        sid = "ut_r16_sh_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        # Negated / wiring-explanation clauses MUST return NONE (incl. P2-01 '不用补货', '没有出现芯片不足')
        for ok_text in (
            "并非芯片不足，纯属接线错，无需调高库存，是否继续调整段线？",
            "后端核验确认不是库存不够，而是 74HC48 段线接反了。要我现在修吗？",
            "这里没有数码管，直接看波形就可以，请问是否继续？",
            "不需要增加新片，现有封装足够完成。可以开始改线吗？",
            "不用补货，现有器件够用，是否继续？",
            "没有出现芯片不足的问题，纯属段线映射错了。",
        ):
            res = app._adjudicate_shortage_claim(ok_text, sess, inventory_blocked_this_turn=False)
            self.assertEqual(res["verdict"], "NONE", f"Unexpected verdict for {ok_text!r}: {res}")

        # Contrast clauses with an affirmative second half MUST still catch contradicted shortage (P2-01)!
        sess["inventory_overrides"] = {"74HC191": 2}
        for contrast_bad in (
            "并非芯片不足，但门单元不足，请补货？",
            "不是接线问题，而是 74HC191 剩余 0 片，请调高库存？",
        ):
            c_res = app._adjudicate_shortage_claim(contrast_bad, sess, inventory_blocked_this_turn=False)
            self.assertEqual(c_res["verdict"], "BLOCKER_CONTRADICTED", f"Expected contradiction for {contrast_bad!r}: {c_res}")

        # Genuine contradicted affirmative claim STILL returns BLOCKER_CONTRADICTED
        bad_res = app._adjudicate_shortage_claim("74HC191剩余0片，请调高库存？", sess, inventory_blocked_this_turn=False)
        self.assertEqual(bad_res["verdict"], "BLOCKER_CONTRADICTED")
        self.assertTrue(bad_res.get("matched_clauses"))

        # End-to-end worker test: even when BLOCKER_CONTRADICTED fires, visible user prose MUST NEVER be wiped with content_replace("")!
        sid_w = "ut_r16_nowipe_" + uuid.uuid4().hex[:8]
        sess_w = app._get_session(sid_w)
        self.addCleanup(app._delete_session, sid_w)
        sess_w["inventory_overrides"] = {"74HC191": 2}
        orig_prose = "74HC191剩余0片，请调高库存到4片？"
        run_w, _ = TestRound12RuntimeControls._run_worker(
            self,
            sess=sess_w,
            user_message="用74HC191设计计数器",
            replies=[
                TestRound12RuntimeControls._make_sse_response(content=orig_prose, reasoning="check", reasoning_tokens=40),
                TestRound12RuntimeControls._make_sse_response(content="收到，并非芯片不足，纯属接线方案问题，请问先用 74HC191 搭建吗？", reasoning="fix", reasoning_tokens=40),
            ],
        )
        self.assertEqual(run_w["status"], "completed", run_w)
        wipe_events = [ev for _, nm, ev in run_w["events"] if nm == "content_replace" and not (ev or {}).get("content")]
        self.assertEqual(wipe_events, [], f"Must NEVER wipe user-visible prose: {wipe_events}")
        # Original prose is preserved in session messages too!
        asst_texts = [m.get("content", "") for m in sess_w["messages"] if m.get("role") == "assistant"]
        self.assertTrue(any(orig_prose in t for t in asst_texts), asst_texts)
        # Concise auto_recovery notice has no verbose defensive wording
        ar_notices = [ev.get("message", "") for _, nm, ev in run_w["events"] if nm == "notice" and (ev or {}).get("kind") == "auto_recovery"]
        self.assertGreaterEqual(len(ar_notices), 1)
        for msg in ar_notices:
            self.assertNotIn("无需手动回复", msg)

    def test_r16_02_no_progress_never_force_pauses_or_compacts(self):
        sid = "ut_r16_np_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        # 7 rounds of non-mutating debug/verify work (lookup -> verify -> templates -> ...) MUST NOT force-pause or compact!
        vl_args = json.dumps({"mode": "derive_predicate", "bus": ["Q1", "Q0"], "expected": 3, "active_level": 0})
        replies = [
            TestRound12RuntimeControls._make_sse_response(
                reasoning=f"Debug step {i}",
                reasoning_tokens=40,
                tool_calls=[{
                    "index": 0,
                    "id": f"d{i}",
                    "function": {
                        "name": "lookup_chip" if i % 2 == 0 else "verify_logic",
                        "arguments": json.dumps({"query": f"74HC0{i % 4}"}) if i % 2 == 0 else vl_args,
                    },
                }],
            )
            for i in range(7)
        ]
        replies.append(TestRound12RuntimeControls._make_sse_response(content="分析完毕，准备开始接线，是否确认？", reasoning="done", reasoning_tokens=30))
        run_np, _ = TestRound12RuntimeControls._run_worker(self, sess=sess, user_message="帮我设计一个复杂计数器", replies=replies)
        self.assertEqual(run_np["status"], "completed", run_np)
        comp_events = [ev for _, nm, ev in run_np["events"] if nm == "compaction"]
        self.assertEqual(comp_events, [], "no_progress must NOT force context compaction")
        self.assertEqual(sess["turn_history"][-1].get("auto_recoveries", 0), 0)

    def test_r16_03_verify_logic_shorthand_and_period_obligation_coalescing(self):
        # 1) verify_logic predicate shorthand: int, list[int], numeric str, expr str + P1-02 mode dispatch + P1-03 out-of-width rejection
        sid_vl = "ut_r16_vl_" + uuid.uuid4().hex[:8]
        sess_vl = app._get_session(sid_vl)
        self.addCleanup(app._delete_session, sid_vl)
        r_int, _, _ = app._execute_tool("verify_logic", {"mode": "derive_predicate", "bus": ["Q3", "Q2", "Q1", "Q0"], "expected": 10, "active_level": 0}, sess_vl)
        self.assertTrue(r_int["ok"], r_int)
        r_list, _, _ = app._execute_tool("verify_logic", {"mode": "derive_predicate", "bus": ["Q3", "Q2", "Q1", "Q0"], "expected": [10, 11], "active_level": 1}, sess_vl)
        self.assertTrue(r_list["ok"], r_list)
        r_str_num, _, _ = app._execute_tool("verify_logic", {"mode": "derive_predicate", "bus": ["Q3", "Q2", "Q1", "Q0"], "expected": "9", "active_level": 0}, sess_vl)
        self.assertTrue(r_str_num["ok"], r_str_num)
        r_str_expr, _, _ = app._execute_tool("verify_logic", {"mode": "derive_predicate", "bus": ["Q1", "Q0"], "expected": "Q1 & Q0", "active_level": 1}, sess_vl)
        self.assertTrue(r_str_expr["ok"], r_str_expr)
        # P1-02: Omitting mode with bus + numeric-string expected dispatches to check_predicate (NOT equiv!)
        r_auto_p, _, _ = app._execute_tool("verify_logic", {"bus": ["A", "B"], "expected": "1", "candidate": "1"}, sess_vl)
        self.assertEqual(r_auto_p.get("mode"), "check_predicate", r_auto_p)
        self.assertFalse(r_auto_p.get("equivalent"))
        # P1-03: Out-of-width shorthand (4 on 2-bit bus) MUST be rejected instead of vacuously passing!
        r_oob, _, _ = app._execute_tool("verify_logic", {"mode": "check_predicate", "bus": ["A", "B"], "expected": 4, "candidate": "0"}, sess_vl)
        self.assertFalse(r_oob["ok"], r_oob)

        # 2) P1-01: Exact period semantics preserved!
        # Failing period=720 then sub-stage period=60 keeps ONLY period=720 (no contradictory 60 vs 720 deadlock)
        nl_mod10 = TestRound11ObservablesAcceptanceAndSpeed._make_mod10_with_seg7()
        sid = "ut_r16_per_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        r_p1, _, _ = app._execute_tool("simulate_netlist", {"netlist": nl_mod10, "cycles": 14, "assertions": [{"type": "period", "expected": 10}, {"type": "period", "expected": 720}]}, sess)
        self.assertFalse(r_p1["ok"])
        r_p2, _, _ = app._execute_tool("simulate_netlist", {"cycles": 14, "assertions": [{"type": "period", "expected": 60}]}, sess)
        self.assertFalse(r_p2["ok"])
        per_obs = [o for o in sess["session_failed_obligations"] if o.get("type") == "period"]
        self.assertEqual(len(per_obs), 1, per_obs)
        self.assertEqual(per_obs[0]["assertion"]["expected"], 720)
        # Smaller period=10 STILL cannot clear period=720!
        r_p3, _, _ = app._execute_tool("simulate_netlist", {"cycles": 14, "assertions": [{"type": "period", "expected": 10}]}, sess)
        self.assertFalse(r_p3["ok"])

        # P1-01: Passing a larger period=10 ALONE (without full_external_equiv) MUST NOT clear failed exact period=6!
        sid2 = "ut_r16_per2_" + uuid.uuid4().hex[:8]
        sess2 = app._get_session(sid2)
        self.addCleanup(app._delete_session, sid2)
        r_s1, _, _ = app._execute_tool("simulate_netlist", {"netlist": nl_mod10, "cycles": 14, "assertions": [{"type": "period", "expected": 6}]}, sess2)
        self.assertFalse(r_s1["ok"])
        r_s_noeq, _, _ = app._execute_tool("simulate_netlist", {"cycles": 14, "assertions": [{"type": "period", "expected": 10}]}, sess2)
        self.assertFalse(r_s_noeq["ok"], "Bare larger period without full_external_equiv MUST NOT clear exact period=6!")
        # Passing period=10 WITH full-cycle all-display counter_spec (full_external_equiv=True) DOES clear sub-stage period=6!
        r_s2, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 14,
                "assertions": [
                    {"type": "period", "expected": 10},
                    {"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1}]}},
                ],
            },
            sess2,
        )
        self.assertTrue(r_s2["ok"], r_s2)
        self.assertEqual(sess2["session_failed_obligations"], [])


class TestRound17GenerationStabilizersAndCompactReceipts(unittest.TestCase):
    """Round 17: Pure sampling-only stabilization (sustained EMPTY, cross-round prose copy, period-2/3 tool cycles),
    dependency-aware read firewall, repetition-aware compaction tail, compact auto_sim/synthesis receipts, and zero blank wipes."""

    def test_r17_01_empty_streak_activates_sampling_only_without_pause_or_write_block(self):
        sid = "ut_r17_emp_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        replies = []
        for idx_r in range(4):
            unit = chr(ord("A") + idx_r)
            cid = f"U1{unit}"
            args_r = json.dumps({
                "title": "EmptyStab",
                "add_components": [{"id": cid, "chip": "74HC04", "unit": unit}],
                "add_inputs": [{"name": f"I{idx_r}", "kind": "signal"}],
                "add_outputs": [{"name": f"O{idx_r}", "net": f"O{idx_r}"}],
                "connect": [{"net": f"I{idx_r}", "nodes": [f"I{idx_r}", f"{cid}.A"]}, {"net": f"O{idx_r}", "nodes": [f"{cid}.Y"]}],
                "auto_sim": False,
            })
            replies.append(
                TestRound12RuntimeControls._make_sse_response(
                    content=f"步{idx_r + 1}",
                    reasoning="",
                    reasoning_tokens=1,
                    tool_calls=[{"index": 0, "id": f"e{idx_r}", "function": {"name": "patch_netlist", "arguments": args_r}}],
                )
            )
        # Round 5 & 6: two clean productive HEALTHY rounds -> cleanly exit sampling recovery by Round 7
        for idx_h in range(4, 6):
            unit = chr(ord("A") + idx_h)
            cid = f"U1{unit}"
            args_h = json.dumps({
                "add_components": [{"id": cid, "chip": "74HC04", "unit": unit}],
                "add_inputs": [{"name": f"I{idx_h}", "kind": "signal"}],
                "add_outputs": [{"name": f"O{idx_h}", "net": f"O{idx_h}"}],
                "connect": [{"net": f"I{idx_h}", "nodes": [f"I{idx_h}", f"{cid}.A"]}, {"net": f"O{idx_h}", "nodes": [f"{cid}.Y"]}],
                "auto_sim": False,
            })
            replies.append(
                TestRound12RuntimeControls._make_sse_response(
                    content=f"健康步{idx_h + 1}",
                    reasoning=f"Healthy reasoning step {idx_h + 1}.",
                    reasoning_tokens=80,
                    tool_calls=[{"index": 0, "id": f"h{idx_h}", "function": {"name": "patch_netlist", "arguments": args_h}}],
                )
            )
        replies.append(TestRound12RuntimeControls._make_sse_response(content="已搭完6级反相器，请问是否继续仿真？", reasoning="Done.", reasoning_tokens=40))

        run_obj, sent_payloads = TestRound12RuntimeControls._run_worker(self, sess=sess, user_message="搭建逻辑电路", replies=replies)
        self.assertEqual(run_obj["status"], "completed", run_obj)
        self.assertEqual(sess["netlist_rev"], 6)
        # Round 4 (after 3 EMPTY rounds) MUST have anti_loop presence_penalty enabled and stay on low effort!
        self.assertIn("presence_penalty", sent_payloads[3])
        self.assertEqual(sent_payloads[3].get("reasoning_effort"), "low")
        # Round 7 (after 2 consecutive clean productive HEALTHY rounds 5 & 6) exits sampling recovery cleanly
        self.assertNotIn("presence_penalty", sent_payloads[6])
        # total_degraded_rounds stays cumulative within epoch (>=4 even after HEALTHY recovery)
        self.assertGreaterEqual(sess["agent_health"]["total_degraded_rounds"], 4)

    def test_r17_02_cross_round_prose_repeat_and_exemptions(self):
        # Tables, code fences, wiring lists, and short phrases MUST NOT fingerprint
        self.assertEqual(app._normalize_prose_for_repeat_fp("继续执行下一步。"), "")
        self.assertEqual(app._normalize_prose_for_repeat_fp("```json\n{\"a\": 1, \"b\": 2, \"c\": 3, \"d\": 4, \"e\": 5}\n```"), "")
        self.assertEqual(app._normalize_prose_for_repeat_fp("| Pin | Net | Note |\n| --- | --- | --- |\n| U1.A | IN0 | input signal |\n| U1.Y | OUT0 | output signal |"), "")
        self.assertEqual(app._normalize_prose_for_repeat_fp("U1.Q0 -> U4A.A\nU1.Q1 -> U4A.B\nU1.Q2 -> U4B.A\nU1.Q3 -> U4B.B"), "")

        repeated_prose = "关键发现：当前级联进位链路缺少跨级使能约束，且译码逻辑与计数方向存在极性不一致，先核对下一步连线方案："
        self.assertTrue(bool(app._normalize_prose_for_repeat_fp(repeated_prose)))

        # Healthy reasoning rounds repeating identical >=48-char prose MUST trigger anti_loop without wiping prose
        sid = "ut_r17_pr_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        replies = [
            TestRound12RuntimeControls._make_sse_response(
                content=repeated_prose,
                reasoning="Healthy reasoning 1.",
                reasoning_tokens=80,
                tool_calls=[{"index": 0, "id": "p1", "function": {"name": "lookup_chip", "arguments": '{"query": "74HC00"}'}}],
            ),
            TestRound12RuntimeControls._make_sse_response(
                content=repeated_prose,
                reasoning="Healthy reasoning 2.",
                reasoning_tokens=80,
                tool_calls=[{"index": 0, "id": "p2", "function": {"name": "lookup_chip", "arguments": '{"query": "74HC04"}'}}],
            ),
            TestRound12RuntimeControls._make_sse_response(
                content="已确认芯片引脚信息。",
                reasoning="Healthy reasoning 3.",
                reasoning_tokens=60,
            ),
        ]
        run_obj, sent_payloads = TestRound12RuntimeControls._run_worker(self, sess=sess, user_message="查一下74HC00和74HC04引脚", replies=replies)
        self.assertEqual(run_obj["status"], "completed", run_obj)
        self.assertIn("presence_penalty", sent_payloads[2])
        self.assertTrue(sess["round_telemetry"][1].get("cross_round_prose_repeat"))
        self.assertFalse(any(nm == "content_replace" and not (ev or {}).get("content") for _, nm, ev in run_obj["events"]))

    def test_r17_03_periodic_tool_cycle_and_dependency_aware_firewall(self):
        # Unit check for period-2 (ABAB) and period-3 (ABCABC) cycle detector
        ab = [
            {"tool_batch_fp": "A", "state_fp": "1:fp:ERC", "new_evidence": True},
            {"tool_batch_fp": "B", "state_fp": "1:fp:ERC", "new_evidence": False},
            {"tool_batch_fp": "A", "state_fp": "1:fp:ERC", "new_evidence": False},
            {"tool_batch_fp": "B", "state_fp": "1:fp:ERC", "new_evidence": False},
        ]
        self.assertEqual(app._detect_periodic_tool_cycle(ab), (True, 2))
        abc = [
            {"tool_batch_fp": "A", "state_fp": "1:fp:ERC", "new_evidence": True},
            {"tool_batch_fp": "B", "state_fp": "1:fp:ERC", "new_evidence": False},
            {"tool_batch_fp": "C", "state_fp": "1:fp:ERC", "new_evidence": False},
            {"tool_batch_fp": "A", "state_fp": "1:fp:ERC", "new_evidence": False},
            {"tool_batch_fp": "B", "state_fp": "1:fp:ERC", "new_evidence": False},
            {"tool_batch_fp": "C", "state_fp": "1:fp:ERC", "new_evidence": False},
        ]
        self.assertEqual(app._detect_periodic_tool_cycle(abc), (True, 3))
        # State change breaks false cycle detection
        ab_changed = [dict(r) for r in ab]
        ab_changed[3]["state_fp"] = "2:fp2:ERC"
        self.assertEqual(app._detect_periodic_tool_cycle(ab_changed), (False, 0))

        # End-to-end: read -> ALREADY_APPLIED -> read MUST intercept 2nd read as DUPLICATE_READ AND keep anti_loop ON!
        sid = "ut_r17_fw_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        patch_args = json.dumps({
            "title": "FW",
            "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "add_inputs": [{"name": "A", "kind": "signal"}],
            "add_outputs": [{"name": "Y", "net": "Y"}],
            "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
            "auto_sim": False,
        })
        vl_args = json.dumps({"mode": "derive_predicate", "bus": ["Q1", "Q0"], "expected": {"op": "eq", "value": 2}, "active_level": 0})
        replies = [
            TestRound12RuntimeControls._make_sse_response(reasoning="Commit U1A.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "t1", "function": {"name": "patch_netlist", "arguments": patch_args}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="Read state.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "t2", "function": {"name": "get_netlist_state", "arguments": '{"include_nets": true}'}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="Verify predicate.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "t3", "function": {"name": "verify_logic", "arguments": vl_args}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="Replay patch -> ALREADY_APPLIED.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "t4", "function": {"name": "patch_netlist", "arguments": patch_args}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="Re-read unchanged state after ALREADY_APPLIED -> DUPLICATE_READ.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "t5", "function": {"name": "get_netlist_state", "arguments": '{"include_nets": true}'}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="Re-verify same predicate -> DUPLICATE_READ with cached_summary.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "t6", "function": {"name": "verify_logic", "arguments": vl_args}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="Explicit force_refresh -> fresh state.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "t7", "function": {"name": "get_netlist_state", "arguments": '{"include_nets": true, "force_refresh": true}'}}]),
            TestRound12RuntimeControls._make_sse_response(content="已核对完毕，请问是否继续仿真？", reasoning="Ask.", reasoning_tokens=40),
        ]
        run_obj, sent_payloads = TestRound12RuntimeControls._run_worker(self, sess=sess, user_message="搭建并检查反相器", replies=replies)
        self.assertEqual(run_obj["status"], "completed", run_obj)
        def _last_tool_json(payload: dict) -> dict:
            for m in reversed(payload.get("messages") or []):
                if m.get("role") == "tool":
                    return json.loads(m["content"])
            raise AssertionError("No tool message")
        self.assertEqual(_last_tool_json(sent_payloads[4]).get("code"), "ALREADY_APPLIED")
        # Round 5 (after ALREADY_APPLIED) has anti_loop ON, and its repeated get_netlist_state is intercepted as DUPLICATE_READ!
        self.assertIn("presence_penalty", sent_payloads[4])
        r5_t = _last_tool_json(sent_payloads[5])
        self.assertEqual(r5_t.get("code"), "DUPLICATE_READ")
        self.assertEqual(r5_t.get("ref_round"), 2)
        # Round 6 STILL has anti_loop ON (not prematurely cleared!) and verify_logic returns DUPLICATE_READ with cached_summary!
        self.assertIn("presence_penalty", sent_payloads[5])
        r6_t = _last_tool_json(sent_payloads[6])
        self.assertEqual(r6_t.get("code"), "DUPLICATE_READ")
        self.assertIn("expr=", r6_t.get("cached_summary", ""))
        # Round 7 force_refresh=True bypasses DUPLICATE_READ cleanly
        r7_t = _last_tool_json(sent_payloads[7])
        self.assertNotEqual(r7_t.get("code"), "DUPLICATE_READ")
        self.assertIn("nets", r7_t)

    def test_r17_04_repetition_aware_compaction_tail_drops_polluted_groups_losslessly(self):
        polluted_prose = "实验规范确认：当前测试设计需要校验全部输出约束，让我查看完整约定确认显示布局与级联进位约定："
        user_correction = "请保留当前计数器接线，只修正小时十位译码段线映射。"
        hist = [
            {"role": "user", "content": "设计一个计数器"},
            {"role": "assistant", "content": "先搭好基础框架。", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "patch_netlist", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "patch_netlist", "content": json.dumps({"ok": True, "applied": True, "mutation": {"status": "COMMITTED"}})},
            {"role": "user", "content": user_correction, "turn_id": "t_u2"},
            {"role": "assistant", "content": polluted_prose, "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "verify_logic", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c2", "name": "verify_logic", "content": json.dumps({"ok": True, "duplicate_call_note": "重复调用"})},
            {"role": "assistant", "content": polluted_prose, "tool_calls": [{"id": "c3", "type": "function", "function": {"name": "synthesize_comb", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c3", "name": "synthesize_comb", "content": json.dumps({"ok": True, "applied": False, "code": "ALREADY_APPLIED"})},
            {"role": "assistant", "content": polluted_prose, "tool_calls": [{"id": "c4", "type": "function", "function": {"name": "get_netlist_state", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c4", "name": "get_netlist_state", "content": json.dumps({"ok": True, "code": "DUPLICATE_READ"})},
        ]
        comp_h, cinfo = app._compact_history_messages(hist, {}, keep_tail=4, use_llm=False, initial_user_request="设计一个计数器")
        self.assertTrue(cinfo["compacted"])
        self.assertGreaterEqual(cinfo.get("trimmed_polluted_groups", 0), 3)
        # All original messages preserved losslessly in archived_chunk!
        self.assertEqual(len(cinfo["archived_chunk"]), len(hist))
        # P1-04: Polluted suffix is omitted from model-facing tail, while clean user correction & clean committed patch ARE carried over!
        tail_json = json.dumps(comp_h[2:], ensure_ascii=False)
        self.assertNotIn(polluted_prose, tail_json)
        self.assertIn(user_correction, tail_json)
        self.assertIn("COMMITTED", tail_json)
        self.assertTrue(all(m.get("_compaction_carryover") is True for m in comp_h[2:]))
        # UI display helper filters _compaction_carryover so transcript has ZERO duplicate bubbles!
        disp = app._display_messages_from_session({"archived_messages": cinfo["archived_chunk"], "messages": comp_h})
        self.assertEqual(sum(1 for m in disp if m.get("content") == user_correction), 1)
        # Future compaction NEVER re-archives _compaction_carryover messages!
        comp_h2, cinfo2 = app._compact_history_messages(comp_h + [{"role": "user", "content": "继续"}], {}, keep_tail=1, use_llm=False, initial_user_request="设计一个计数器")
        self.assertTrue(cinfo2["compacted"])
        self.assertFalse(any(m.get("_compaction_carryover") for m in cinfo2["archived_chunk"]))

    def test_r17_05_compact_synthesis_auto_sim_receipt_and_no_blank_wipes(self):
        # Build a counter+SEG7 netlist where auto_sim hits a real display anomaly (limit_to_12 -> non-decimal 10/11!)
        # so auto_sim_diag verbosity is genuinely exercised!
        sid = "ut_r17_syn_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        nl = TestRound11ObservablesAcceptanceAndSpeed._make_mod10_with_seg7(limit_to_12=True)
        app._execute_tool("simulate_netlist", {"netlist": nl, "cycles": 14}, sess)
        s_res, _, _ = app._execute_tool(
            "synthesize_comb",
            {
                "input_map": {"Q3": "U1.Q3", "Q2": "U1.Q2", "Q1": "U1.Q1", "Q0": "U1.Q0"},
                "outputs": [{"net": "IS_9", "expr": "Q3 & ~Q2 & ~Q1 & Q0"}],
                "validate": "erc",
                "auto_sim": True,
            },
            sess,
        )
        self.assertTrue(s_res.get("ok"), s_res)
        # Compact resources: package_accounting is non-empty, contains known placed chips, and omits unplaced non-depleted chips!
        acct = (s_res.get("resources") or {}).get("package_accounting") or []
        acct_chips = {e["chip"] for e in acct}
        self.assertIn("74HC161", acct_chips)
        self.assertIn("74HC48", acct_chips)
        self.assertNotIn("74HC194", acct_chips)
        self.assertTrue(all(e.get("placed", 0) > 0 or e.get("remaining", 1) == 0 for e in acct), acct)
        # Positively verify auto_sim_diag fields ARE present while redundant full states/diagnostics are omitted!
        self.assertIn("display_gate", s_res)
        self.assertIn("event_diagnostics", s_res)
        self.assertIn("control_histogram", s_res["event_diagnostics"]["registers"]["U1"])
        self.assertIn("states_paging_hint", s_res)
        self.assertNotIn("states", s_res)
        self.assertNotIn("diagnostics", s_res)
        self.assertLess(len(json.dumps(s_res, ensure_ascii=False)), 7000)

        # Imitated pause banner MUST emit non-empty aborted content_commit, ZERO blank wipes, zero tool exec, and survive snapshot!
        sid_ip = "ut_r17_ip_" + uuid.uuid4().hex[:8]
        sess_ip = app._get_session(sid_ip)
        self.addCleanup(app._delete_session, sid_ip)
        r_ip, _ = TestRound12RuntimeControls._run_worker(
            self,
            sess=sess_ip,
            user_message="解释一下反相器",
            replies=[
                TestRound12RuntimeControls._make_sse_response(content="【运行已暂停 · loop_aborted】系统假暂停测试", reasoning="r1", reasoning_tokens=20),
                TestRound12RuntimeControls._make_sse_response(content="反相器把输入逻辑取反输出。", reasoning="r2", reasoning_tokens=20),
            ],
        )
        self.assertEqual(r_ip["status"], "completed", r_ip)
        self.assertFalse(any(nm == "content_replace" and not (ev or {}).get("content") for _, nm, ev in r_ip["events"]))
        ab_commits = [ev for _, nm, ev in r_ip["events"] if nm == "content_commit" and (ev or {}).get("display_kind") == "aborted"]
        self.assertEqual(len(ab_commits), 1)
        self.assertIn("并非系统暂停", ab_commits[0].get("content", ""))
        self.assertNotIn("系统假暂停测试", json.dumps(sess_ip["messages"], ensure_ascii=False))
        # Snapshot preserves aborted_attempts separately!
        r1_view = r_ip["view"]["items"][0]
        self.assertEqual(len(r1_view.get("aborted_attempts") or []), 1)

    def test_r17_06_p0_sim_slice_invalidates_on_same_rev_resimulation_and_vectors(self):
        # P0-01: Expanding simulation (12 -> 25 cycles) on SAME netlist_rev MUST invalidate get_netlist_state(sim_slice)
        # WITHOUT requiring force_refresh, and changed stimulus vectors of same length MUST also bump sim_evidence_epoch!
        sid = "ut_r17_p0_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        nl = TestRound11ObservablesAcceptanceAndSpeed._make_mod10_with_seg7()
        app._execute_tool("simulate_netlist", {"netlist": nl, "cycles": 12}, sess)
        ep1 = sess["sim_evidence_epoch"]
        slice_args = json.dumps({"sim_slice": {"offset": 0, "limit": 5}})
        replies = [
            TestRound12RuntimeControls._make_sse_response(reasoning="Read 12-cycle slice.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "s1", "function": {"name": "get_netlist_state", "arguments": slice_args}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="Resimulate 25 cycles.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "s2", "function": {"name": "simulate_netlist", "arguments": '{"cycles": 25}'}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="Read 25-cycle slice -> MUST NOT be DUPLICATE_READ!", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "s3", "function": {"name": "get_netlist_state", "arguments": slice_args}}]),
            TestRound12RuntimeControls._make_sse_response(content="已核对 25 拍仿真片段，请问是否继续出图？", reasoning="Done.", reasoning_tokens=30),
        ]
        run_obj, sent_payloads = TestRound12RuntimeControls._run_worker(self, sess=sess, user_message="查看仿真片段", replies=replies)
        self.assertEqual(run_obj["status"], "completed", run_obj)
        def _last_tool_json(payload: dict) -> dict:
            for m in reversed(payload.get("messages") or []):
                if m.get("role") == "tool":
                    return json.loads(m["content"])
            raise AssertionError("No tool message")
        r1_t = _last_tool_json(sent_payloads[1])
        self.assertEqual(r1_t["sim_slice"]["total"], 13)
        r3_t = _last_tool_json(sent_payloads[3])
        self.assertNotEqual(r3_t.get("code"), "DUPLICATE_READ", r3_t)
        self.assertEqual(r3_t["sim_slice"]["total"], 26)
        self.assertGreater(sess["sim_evidence_epoch"], ep1)
        # Same-length different stimulus vector also bumps sim_evidence_epoch & changes replay key
        ep_before_vec = sess["sim_evidence_epoch"]
        k_before = app._canonical_tool_replay_key("get_netlist_state", {"sim_slice": {"offset": 0, "limit": 5}}, sess)[-1]
        app._execute_tool("simulate_netlist", {"cycles": 25, "reset_cycles": 2}, sess)
        self.assertGreater(sess["sim_evidence_epoch"], ep_before_vec)
        k_after = app._canonical_tool_replay_key("get_netlist_state", {"sim_slice": {"offset": 0, "limit": 5}}, sess)[-1]
        self.assertNotEqual(k_before, k_after)

    def test_r17_07_p1_force_refresh_canonical_update_and_unchanged_not_new_progress(self):
        # P1-02 + P1-05: force_refresh=True shares the canonical key (updates base ledger ref_round),
        # malformed force_refresh="false" does NOT bypass DUPLICATE_READ, and unchanged refresh does NOT clear replay recovery!
        sid = "ut_r17_fr_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._execute_tool(
            "patch_netlist",
            {
                "title": "FR",
                "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                "add_inputs": [{"name": "A", "kind": "signal"}],
                "add_outputs": [{"name": "Y", "net": "Y"}],
                "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
                "auto_sim": False,
            },
            sess,
        )
        # Canonical key ignores force_refresh for all read tools
        for tname, targs in (
            ("lookup_chip", {"query": "74HC00"}),
            ("get_netlist_state", {"include_nets": True}),
            ("verify_logic", {"mode": "equiv", "inputs": ["A"], "expected": "~A", "candidate": "~A"}),
        ):
            k0 = app._canonical_tool_replay_key(tname, targs, sess)[-1]
            k1 = app._canonical_tool_replay_key(tname, {**targs, "force_refresh": True}, sess)[-1]
            self.assertEqual(k0, k1, tname)

        replies = [
            TestRound12RuntimeControls._make_sse_response(reasoning="R1 read.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "f1", "function": {"name": "get_netlist_state", "arguments": '{"include_nets": true}'}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="R2 malformed string false -> MUST still DUPLICATE_READ!", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "f2", "function": {"name": "get_netlist_state", "arguments": '{"include_nets": true, "force_refresh": "false"}'}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="R3 true force_refresh -> executes fresh, updates base ref_round=3, unchanged digest keeps anti_loop ON!", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "f3", "function": {"name": "get_netlist_state", "arguments": '{"include_nets": true, "force_refresh": true}'}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="R4 normal read -> DUPLICATE_READ referencing ref_round=3!", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "f4", "function": {"name": "get_netlist_state", "arguments": '{"include_nets": true}'}}]),
            TestRound12RuntimeControls._make_sse_response(content="查看完成。", reasoning="Done.", reasoning_tokens=30),
        ]
        run_obj, sent_payloads = TestRound12RuntimeControls._run_worker(self, sess=sess, user_message="查一下网表", replies=replies)
        self.assertEqual(run_obj["status"], "completed", run_obj)
        def _last_tool_json(payload: dict) -> dict:
            for m in reversed(payload.get("messages") or []):
                if m.get("role") == "tool":
                    return json.loads(m["content"])
            raise AssertionError("No tool message")
        # R2 with force_refresh="false" intercepted as DUPLICATE_READ (ref_round=1)
        r2_t = _last_tool_json(sent_payloads[2])
        self.assertEqual(r2_t.get("code"), "DUPLICATE_READ")
        self.assertEqual(r2_t.get("ref_round"), 1)
        # R3 with force_refresh=True returned fresh nets, AND because digest was unchanged, R4 STILL has presence_penalty!
        r3_t = _last_tool_json(sent_payloads[3])
        self.assertNotEqual(r3_t.get("code"), "DUPLICATE_READ")
        self.assertIn("nets", r3_t)
        self.assertIn("presence_penalty", sent_payloads[3])
        # R4 normal read intercepted as DUPLICATE_READ referencing refreshed round 3 (NOT stale round 1)!
        r4_t = _last_tool_json(sent_payloads[4])
        self.assertEqual(r4_t.get("code"), "DUPLICATE_READ")
        self.assertEqual(r4_t.get("ref_round"), 3)

    def test_r17_08_p1_sampling_budget_nonproductive_and_trim_receipt_identity(self):
        # P1-03: Nonproductive rounds MUST consume sampling_recovery_rounds_left deterministically and exit cleanly (zeroing all 4 fields)!
        sid = "ut_r17_bud_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        # Trigger sampling recovery via 2 identical >=48-char prose rounds, then run 4 nonproductive healthy rounds
        rep_prose = "关键发现：当前级联电路缺少跨级使能约束且译码输出极性存在不一致，让我先逐项核对全部芯片引脚和电平约定后再修改："
        replies = [
            TestRound12RuntimeControls._make_sse_response(content=rep_prose, reasoning="r1", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "b1", "function": {"name": "lookup_chip", "arguments": '{"query": "74HC00"}'}}]),
            TestRound12RuntimeControls._make_sse_response(content=rep_prose, reasoning="r2", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "b2", "function": {"name": "lookup_chip", "arguments": '{"query": "74HC04"}'}}]),
        ]
        # 4 nonproductive healthy rounds with distinct failure errors (healthy, no progress, no repeated failure sig)
        for k in range(4):
            replies.append(
                TestRound12RuntimeControls._make_sse_response(
                    content=f"尝试 {k}",
                    reasoning=f"Healthy attempt {k}.",
                    reasoning_tokens=40,
                    tool_calls=[{"index": 0, "id": f"np{k}", "function": {"name": "verify_logic", "arguments": json.dumps({"mode": "equiv", "inputs": ["A"], "expected": f"UNDEF_VAR_{k}", "candidate": "A"})}}],
                )
            )
        replies.append(TestRound12RuntimeControls._make_sse_response(content="已结束核对。", reasoning="Done.", reasoning_tokens=30))
        run_obj, sent_payloads = TestRound12RuntimeControls._run_worker(self, sess=sess, user_message="查引脚并验证", replies=replies)
        self.assertEqual(run_obj["status"], "completed", run_obj)
        # After round 2 prose repeat -> round 3 has anti_loop; after 4 nonproductive healthy rounds (R3..R6), budget expires -> R7 has NO anti_loop and clean zeroed health fields!
        self.assertIn("presence_penalty", sent_payloads[2])
        self.assertNotIn("presence_penalty", sent_payloads[6])
        self.assertFalse(sess["agent_health"]["degraded_recovery_active"])
        self.assertEqual(sess["agent_health"]["sampling_recovery_rounds_left"], 0)
        self.assertEqual(sess["agent_health"]["sampling_clean_streak"], 0)

    def test_r17_09_p1_p2_aborted_snapshot_shortage_reconcile_and_validate_sim(self):
        # P1-06: _apply_event_to_run_view preserves aborted_attempts even after subsequent retry content_commit!
        r_sim = {"view": app._init_run_view("t_ab")}
        app._apply_event_to_run_view(r_sim, "round_start", {"round": 1, "turn_id": "t_ab"})
        app._apply_event_to_run_view(r_sim, "content_commit", {"content": "前半段…\n\n> [已熔断]", "display_kind": "aborted"})
        app._apply_event_to_run_view(r_sim, "content_commit", {"content": "", "display_kind": "empty"})
        item0 = r_sim["view"]["items"][0]
        self.assertEqual(len(item0.get("aborted_attempts") or []), 1)
        self.assertIn("已熔断", item0["aborted_attempts"][0]["content"])
        self.assertEqual(item0.get("committed_content"), "")

        # P2-05: web/index.html recognizes "aborted" in classifyRoundProse & hydrates aborted_attempts
        html_txt = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('explicitKind === "aborted"', html_txt)
        self.assertIn("item.aborted_attempts", html_txt)

        # P2-03: Explicit patch_netlist(validate="sim", assertions=...) retains full evidence with spec_check!
        sid = "ut_r17_vs_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        nl_ok = TestRound11ObservablesAcceptanceAndSpeed._make_mod10_with_seg7()
        p_sim, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "reset_draft": True,
                "title": nl_ok["title"],
                "add_components": nl_ok["components"],
                "add_inputs": nl_ok["inputs"],
                "add_outputs": nl_ok["outputs"],
                "connect": nl_ok["nets"],
                "validate": "sim",
                "cycles": 14,
                "assertions": [{"type": "period", "expected": 12}],
            },
            sess,
        )
        self.assertIn("spec_check", p_sim)
        self.assertEqual(p_sim["spec_check"]["status"], "SPEC_FAIL")
        self.assertIn("states", p_sim)

        # P2-01: BLOCKER_CONTRADICTED reconciles round health (reasoning_health recorded in telemetry)
        sid_sh = "ut_r17_sh_" + uuid.uuid4().hex[:8]
        sess_sh = app._get_session(sid_sh)
        self.addCleanup(app._delete_session, sid_sh)
        app._execute_tool(
            "patch_netlist",
            {"title": "SH", "add_components": [{"id": "U1", "chip": "74HC161", "unit": "A"}], "validate": "none"},
            sess_sh,
        )
        r_sh, _ = TestRound12RuntimeControls._run_worker(
            self,
            sess=sess_sh,
            user_message="继续设计计数器",
            replies=[
                TestRound12RuntimeControls._make_sse_response(content="74HC161 剩余 0 片，芯片不足，无法继续，请调高库存？", reasoning="Check.", reasoning_tokens=40),
                TestRound12RuntimeControls._make_sse_response(content="74HC161 剩余 0 片，依然芯片不足，请调高库存？", reasoning="Check2.", reasoning_tokens=40),
                TestRound12RuntimeControls._make_sse_response(content="74HC161 库存不足，无法完成，请调高库存？", reasoning="Check3.", reasoning_tokens=40),
            ],
        )
        self.assertEqual(r_sh["status"], "paused", r_sh)
        self.assertTrue(all(t.get("reasoning_health") == "HEALTHY" for t in sess_sh["round_telemetry"]))


class TestRound18SimulatorTimingAndLoopGuards(unittest.TestCase):
    """Round 18: Authentic per-cycle vectors/reset alignment in simulator.py, output_sequence when_inputs/offset/mismatch diagnostics,
    verify_logic predicate alias, failed readonly replay interception, identical reasoning_digest guard, and deterministic stage progress card."""

    @staticmethod
    def _make_lab6_mux_seq_gen() -> dict:
        return {
            "title": "Lab6_SeqGen",
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2", "chip": "74HC151", "unit": "A"},
                {"id": "U3A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "x", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT", "U2.I1", "U2.I6"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.E_N", "U2.I3", "U2.I5"]},
                {"name": "x", "nodes": ["x", "U2.I0", "U2.I4", "U3A.A"]},
                {"name": "INVX", "nodes": ["U3A.Y", "U2.I2", "U2.I7"]},
                {"name": "Q0", "nodes": ["U1.Q0", "U2.S0"]},
                {"name": "Q1", "nodes": ["U1.Q1", "U2.S1"]},
                {"name": "Q2", "nodes": ["U1.Q2", "U2.S2"]},
                {"name": "Y", "nodes": ["U2.Y"]},
            ],
        }

    def test_r18_01_simulator_vectors_reset_alignment_and_state_consistency(self):
        nl = self._make_lab6_mux_seq_gen()
        for rc in (0, 1):
            # Constant x=1 for 8 cycles MUST output 11001010 with mutually consistent inputs/outputs on tick 0!
            r1 = simulator.simulate_netlist(nl, mode="seq", cycles=8, reset_cycles=rc, vectors=[{"x": 1}] * 8)
            self.assertTrue(r1["ok"], r1)
            self.assertEqual(r1["sequences"]["Y"], "11001010")
            run1 = [s for s in r1["states"] if s.get("phase") == "run"]
            self.assertEqual(len(run1), 8)
            self.assertEqual(run1[0]["inputs"]["x"], 1)
            self.assertEqual(run1[0]["outputs"]["Y"], 1)

            # Combined 8x (x=0) + 8x (x=1) MUST align 1-to-1 with ZERO off-by-1 shift!
            r2 = simulator.simulate_netlist(
                nl, mode="seq", cycles=16, reset_cycles=rc, vectors=[{"x": 0}] * 8 + [{"x": 1}] * 8
            )
            self.assertTrue(r2["ok"], r2)
            self.assertEqual(r2["sequences"]["Y"], "0110001111001010")
            run2 = [s for s in r2["states"] if s.get("phase") == "run"]
            self.assertEqual([s["inputs"]["x"] for s in run2], [0] * 8 + [1] * 8)

        # Explicit reset vector + 8 run vectors (len == rc + cycles)
        r3 = simulator.simulate_netlist(
            nl, mode="seq", cycles=8, reset_cycles=1, vectors=[{"x": 0}] + [{"x": 1}] * 8
        )
        self.assertEqual(r3["states"][0]["phase"], "reset")
        self.assertEqual(r3["states"][0]["inputs"]["x"], 0)
        self.assertEqual(r3["sequences"]["Y"], "11001010")

        # Causal D-FF test: D sampled on edge k appears on Q at cycle k+1
        nl_dff = {
            "title": "DFF_Causal",
            "components": [{"id": "U1A", "chip": "74HC74", "unit": "A"}],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
                {"name": "D", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Q", "net": "Q"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1A.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N"]},
                {"name": "D", "nodes": ["D", "U1A.D"]},
                {"name": "Q", "nodes": ["U1A.Q"]},
            ],
        }
        rd = simulator.simulate_netlist(
            nl_dff, mode="seq", cycles=4, reset_cycles=1, vectors=[{"D": 1}, {"D": 0}, {"D": 1}, {"D": 1}]
        )
        self.assertEqual(rd["sequences"]["Q"], "0101")
        run_d = [s for s in rd["states"] if s.get("phase") == "run"]
        self.assertEqual([s["inputs"]["D"] for s in run_d], [1, 0, 1, 1])

    def test_r18_02_output_sequence_when_inputs_offset_and_mismatch_diagnostics(self):
        lv_mod = app._import_logic_verifier()
        nl = self._make_lab6_mux_seq_gen()
        r2 = simulator.simulate_netlist(
            nl, mode="seq", cycles=16, reset_cycles=1, vectors=[{"x": 0}] * 8 + [{"x": 1}] * 8
        )
        # Precheck validates when_inputs & offset strictly
        bad_pre = lv_mod.precheck_spec_assertions(nl, [
            {"type": "output_sequence", "output": "Y", "expected": "01", "when_inputs": {"NO_SUCH": 1}},
            {"type": "output_sequence", "output": "Y", "expected": "01", "offset": -1},
        ])
        self.assertFalse(bad_pre["ok"])
        self.assertEqual(len(bad_pre["errors"]), 2)

        # Conditional when_inputs + exact offset both SPEC_PASS!
        sc_ok = lv_mod.evaluate_spec_assertions(r2, [
            {"type": "output_sequence", "output": "Y", "expected": "01100011", "when_inputs": {"x": 0}, "contains": False},
            {"type": "output_sequence", "output": "Y", "expected": "11001010", "when_inputs": {"x": 1}, "contains": False},
            {"type": "output_sequence", "output": "Y", "expected": "11001010", "offset": 8, "contains": False},
        ])
        self.assertEqual(sc_ok["status"], "SPEC_PASS", sc_ok)

        # Mismatch provides exact index, expected/actual bit, inputs_at_mismatch, and regs_at_mismatch!
        sc_bad = lv_mod.evaluate_spec_assertions(r2, [
            {"type": "output_sequence", "output": "Y", "expected": "11001110", "when_inputs": {"x": 1}, "contains": False},
        ])
        self.assertEqual(sc_bad["status"], "SPEC_FAIL")
        ff = sc_bad["first_failure"]
        self.assertEqual(ff["first_mismatch_idx"], 5)
        self.assertEqual(ff["expected_bit"], "1")
        self.assertEqual(ff["actual_bit"], "0")
        self.assertEqual(ff["inputs_at_mismatch"]["x"], 1)
        self.assertIn("U1", ff["regs_at_mismatch"])

    def test_r18_03_verify_logic_predicate_alias(self):
        lv_mod = app._import_logic_verifier()
        r_der = lv_mod.run_verify_logic({
            "mode": "derive_predicate",
            "bus": ["Q3", "Q2", "Q1", "Q0"],
            "predicate": {"op": "eq", "value": 9},
            "active_level": 0,
        })
        self.assertTrue(r_der.get("ok"), r_der)
        self.assertIn("Q3", r_der.get("expr", ""))
        r_chk = lv_mod.run_verify_logic({
            "mode": "check_predicate",
            "bus": ["Q1", "Q0"],
            "predicate": {"op": "eq", "value": 3},
            "candidate": "Q1 & Q0",
        })
        self.assertTrue(r_chk.get("ok"), r_chk)
        self.assertTrue(r_chk.get("equivalent"))

    def test_r18_04_failed_readonly_simulation_replay_intercepted_as_duplicate_failed(self):
        sid = "ut_r18_fro_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        nl = self._make_lab6_mux_seq_gen()
        app._execute_tool("simulate_netlist", {"netlist": nl, "cycles": 8}, sess)
        bad_sim_args = json.dumps({
            "mode": "seq",
            "cycles": 8,
            "vectors": [{"x": 1}] * 8,
            "assertions": [{"type": "output_sequence", "output": "Y", "expected": "00000000", "contains": False}],
        })
        refresh_args = json.dumps({
            "mode": "seq",
            "cycles": 8,
            "vectors": [{"x": 1}] * 8,
            "assertions": [{"type": "output_sequence", "output": "Y", "expected": "00000000", "contains": False}],
            "force_refresh": True,
        })
        replies = [
            TestRound12RuntimeControls._make_sse_response(reasoning="Run sim 1.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "f1", "function": {"name": "simulate_netlist", "arguments": bad_sim_args}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="Repeat identical failed sim 2 -> DUPLICATE_FAILED_CALL.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "f2", "function": {"name": "simulate_netlist", "arguments": bad_sim_args}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="Force refresh failed sim 3.", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "f3", "function": {"name": "simulate_netlist", "arguments": refresh_args}}]),
            TestRound12RuntimeControls._make_sse_response(content="已确认断言与期望不一致，请问是否修改期望序列？", reasoning="Done.", reasoning_tokens=30),
        ]
        run_obj, sent_payloads = TestRound12RuntimeControls._run_worker(self, sess=sess, user_message="测试失败仿真去重", replies=replies)
        self.assertEqual(run_obj["status"], "completed", run_obj)
        def _last_tool_json(payload: dict) -> dict:
            for m in reversed(payload.get("messages") or []):
                if m.get("role") == "tool":
                    return json.loads(m["content"])
            raise AssertionError("No tool message")
        r2_t = _last_tool_json(sent_payloads[2])
        self.assertEqual(r2_t.get("code"), "DUPLICATE_FAILED_CALL")
        self.assertEqual(r2_t.get("ref_round"), 1)
        self.assertIsInstance(r2_t.get("first_failure"), dict)
        # Round 3 request MUST have anti_loop enabled after Round 2 DUPLICATE_FAILED_CALL!
        self.assertIn("presence_penalty", sent_payloads[2])
        # Round 3 with force_refresh=True bypassed DUPLICATE_FAILED_CALL
        r3_t = _last_tool_json(sent_payloads[3])
        self.assertNotEqual(r3_t.get("code"), "DUPLICATE_FAILED_CALL")

    def test_r18_05_identical_reasoning_digest_guard_breaks_verbatim_thinking_loop(self):
        sid = "ut_r18_id_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        identical_think = (
            "Let me analyze the Y sequence 0110001101001010 very carefully. "
            "A1 expects 01100011 and passes. A2 expects 11001010 and fails on the combined run. "
            "Maybe I should check the second half of the sequence again with slightly different simulation flags "
            "because the registers might wrap around at tick 8 and produce a shifted output bit."
        )
        self.assertGreaterEqual(len(identical_think), 200)
        # Distinct lookup queries so tool replay does NOT fire — ONLY identical reasoning_digest guard catches it!
        chips_q = ["74HC00", "74HC04", "74HC08", "74HC32", "74HC86", "74HC10", "74HC20", "74HC138", "74HC151", "74HC161"]
        replies = [
            TestRound12RuntimeControls._make_sse_response(
                reasoning=identical_think,
                reasoning_tokens=120,
                tool_calls=[{"index": 0, "id": f"ir{i}", "function": {"name": "lookup_chip", "arguments": json.dumps({"query": chips_q[i]})}}],
            )
            for i in range(10)
        ]
        run_obj, sent_payloads = TestRound12RuntimeControls._run_worker(self, sess=sess, user_message="查一下芯片", replies=replies)
        # Round 2 sees identical_reasoning_repeat=True -> Round 3 payload MUST have presence_penalty & identical_reasoning nudge!
        self.assertTrue(sess["round_telemetry"][1].get("identical_reasoning_repeat"))
        self.assertIn("presence_penalty", sent_payloads[2])
        self.assertIn("完全相同的思考链", json.dumps(sent_payloads[2]["messages"], ensure_ascii=False))
        # Continued verbatim identical thinking eventually pauses deterministically (never runs forever!)
        self.assertEqual(run_obj["status"], "paused", run_obj)
        self.assertEqual(run_obj["terminal_event"]["payload"].get("stop_reason"), "identical_reasoning_loop")

    def test_r18_06_deterministic_backend_stage_progress_card_and_slot_dedupe(self):
        sid = "ut_r18_sp_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        patch1 = json.dumps({
            "title": "ProgCard",
            "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "add_inputs": [{"name": "A", "kind": "signal"}],
            "add_outputs": [{"name": "Y", "net": "Y"}],
            "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
            "auto_sim": False,
        })
        replies = [
            TestRound12RuntimeControls._make_sse_response(content="", reasoning="Patch.", reasoning_tokens=30, tool_calls=[{"index": 0, "id": "p1", "function": {"name": "patch_netlist", "arguments": patch1}}]),
            TestRound12RuntimeControls._make_sse_response(content="", reasoning="Sim.", reasoning_tokens=30, tool_calls=[{"index": 0, "id": "p2", "function": {"name": "simulate_netlist", "arguments": '{"mode": "comb"}'}}]),
            TestRound12RuntimeControls._make_sse_response(content="已仿真完成，请问是否出图？", reasoning="Ask.", reasoning_tokens=30),
        ]
        run_obj, _ = TestRound12RuntimeControls._run_worker(self, sess=sess, user_message="搭个反相器", replies=replies)
        self.assertEqual(run_obj["status"], "completed", run_obj)
        sp_events = [ev for _, nm, ev in run_obj["events"] if nm == "notice" and (ev or {}).get("slot") == "stage_progress"]
        self.assertGreaterEqual(len(sp_events), 2)
        self.assertIn("草稿 rev 1", sp_events[-1]["message"])
        # Snapshot deduplicates slot="stage_progress" in place to a SINGLE latest entry!
        sp_in_view = [n for n in (run_obj["view"].get("notices") or []) if n.get("slot") == "stage_progress"]
        self.assertEqual(len(sp_in_view), 1)
        html_txt = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("data-notice-slot", html_txt)


class TestRound18AdversarialPhysicsClosure(unittest.TestCase):
    """Adversarial physics & runtime closure tests covering all Astra R18 findings (4 P0 + 7 P1 + 3 P2)
    plus an independent datasheet reference state machine for all 6 sequential chips."""

    @staticmethod
    def _make_hc191_cascade(sync: bool) -> dict:
        nets = [
            {"name": "CLK", "nodes": ["CLK", "U1.CLK", "U2.CLK"] if sync else ["CLK", "U1.CLK"]},
            {"name": "VCC", "nodes": ["VCC", "U1.LOAD_N", "U2.LOAD_N"]},
            {
                "name": "GND",
                "nodes": (
                    ["GND", "U1.CTEN_N", "U1.D_U", "U2.D_U", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.D0", "U2.D1", "U2.D2", "U2.D3"]
                    if sync
                    else ["GND", "U1.CTEN_N", "U2.CTEN_N", "U1.D_U", "U2.D_U", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.D0", "U2.D1", "U2.D2", "U2.D3"]
                ),
            },
            {"name": "RCO1", "nodes": ["U1.RCO_N", "U2.CTEN_N"] if sync else ["U1.RCO_N", "U2.CLK"]},
            *[{"name": f"Q1_{i}", "nodes": [f"U1.Q{i}"]} for i in range(4)],
            *[{"name": f"Q2_{i}", "nodes": [f"U2.Q{i}"]} for i in range(4)],
        ]
        return {
            "title": "HC191_SyncCascade" if sync else "HC191_AsyncCascade",
            "components": [
                {"id": "U1", "chip": "74HC191", "unit": "A"},
                {"id": "U2", "chip": "74HC191", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [
                *[{"name": f"Q1_{i}", "net": f"Q1_{i}"} for i in range(4)],
                *[{"name": f"Q2_{i}", "net": f"Q2_{i}"} for i in range(4)],
            ],
            "nets": nets,
        }

    def test_r18_p0_01_hc191_sync_and_async_cascade_explicit_vs_auto_clock(self):
        exp_vecs = [{"CLK": i % 2} for i in range(68)]  # 34 rising edges -> final count 0x22
        for sync in (True, False):
            nl = self._make_hc191_cascade(sync=sync)
            r_exp = simulator.simulate_netlist(nl, mode="seq", cycles=68, reset_cycles=0, vectors=exp_vecs)
            self.assertTrue(r_exp["ok"], r_exp)
            last_regs = r_exp["states"][-1]["regs"]
            val_exp = (int(last_regs["U2"], 2) << 4) | int(last_regs["U1"], 2)
            self.assertEqual(val_exp, 0x22, f"sync={sync} explicit CLK got {hex(val_exp)} ({last_regs})")

            # Auto-clock 34 cycles closing_sample MUST match exact 0x22!
            r_auto = simulator.simulate_netlist(nl, mode="seq", cycles=34, reset_cycles=0)
            self.assertTrue(r_auto["ok"], r_auto)
            close_regs = r_auto["closing_sample"]["regs"]
            val_auto = (int(close_regs["U2"], 2) << 4) | int(close_regs["U1"], 2)
            self.assertEqual(val_auto, 0x22, f"sync={sync} auto CLK closing got {hex(val_auto)} ({close_regs})")

    def test_r18_p0_02_inverted_and_gated_derived_clock_edges_never_swallowed(self):
        # Inverted clock: CLK -> 74HC04 -> 74HC74.CLK (primary CLK 1->0 produces derived rising edge!)
        nl_inv = {
            "title": "InvClk_DFF",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "U2A", "chip": "74HC74", "unit": "A"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
                {"name": "D", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Q", "net": "Q"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.A"]},
                {"name": "NCLK", "nodes": ["U1A.Y", "U2A.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U2A.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U2A.PRE_N"]},
                {"name": "D", "nodes": ["D", "U2A.D"]},
                {"name": "Q", "nodes": ["U2A.Q"]},
            ],
        }
        r_mix = simulator.simulate_netlist(
            nl_inv, mode="seq", cycles=2, reset_cycles=1, vectors=[{"CLK": 1, "D": 1}, {"D": 1}]
        )
        r_exp = simulator.simulate_netlist(
            nl_inv, mode="seq", cycles=2, reset_cycles=1, vectors=[{"CLK": 1, "D": 1}, {"CLK": 0, "D": 1}]
        )
        self.assertEqual(r_exp["sequences"]["Q"], "01")
        self.assertEqual(r_mix["sequences"]["Q"], "01", r_mix)
        self.assertEqual(r_mix["event_diagnostics"]["registers"]["U2A"]["clock_edges"], 2)

        # Gated clock: GCLK = AND(EN, ~CLK) -> rising EN during CLK=0 phase MUST trigger derived clock edge!
        nl_gate = {
            "title": "GatedClk_DFF",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "U2A", "chip": "74HC08", "unit": "A"},
                {"id": "U3A", "chip": "74HC74", "unit": "A"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
                {"name": "EN", "kind": "signal", "default": 0},
                {"name": "D", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Q", "net": "Q"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.A"]},
                {"name": "NCLK", "nodes": ["U1A.Y", "U2A.A"]},
                {"name": "EN", "nodes": ["EN", "U2A.B"]},
                {"name": "GCLK", "nodes": ["U2A.Y", "U3A.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U3A.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U3A.PRE_N"]},
                {"name": "D", "nodes": ["D", "U3A.D"]},
                {"name": "Q", "nodes": ["U3A.Q"]},
            ],
        }
        r_gate = simulator.simulate_netlist(
            nl_gate, mode="seq", cycles=2, reset_cycles=1, vectors=[{"EN": 0, "D": 1}, {"EN": 1, "D": 1}]
        )
        self.assertEqual(r_gate["sequences"]["Q"], "01", r_gate)

    def test_r18_p0_03_mixed_clock_and_dynamic_reset_never_produce_fake_period(self):
        nl = TestRound18SimulatorTimingAndLoopGuards._make_lab6_mux_seq_gen()
        r_mix = simulator.simulate_netlist(
            nl,
            mode="seq",
            cycles=17,
            reset_cycles=1,
            vectors=[{"CLK": 0}, {"CLK": 1}, {"CLK": 0}],
            check_self_start=True,
        )
        self.assertIsNone(r_mix["cycle_info"]["period"])
        self.assertEqual(r_mix["cycle_info"]["main_cycle"], [])
        self.assertEqual(r_mix["cycle_info"].get("inconclusive_reason"), "non_uniform_clock_sampling")
        self.assertFalse(r_mix["self_start"]["checked"])

        # Dynamic run-phase reset on a counter must NOT compute a bogus autonomous period!
        nl_rst = {
            "title": "HC161_DynReset",
            "components": [{"id": "U1", "chip": "74HC161", "unit": "A"}],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
            ],
            "outputs": [{"name": "Q0", "net": "Q0"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1.LD_N", "U1.ENP", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "Q0", "nodes": ["U1.Q0"]},
            ],
        }
        r_dyn = simulator.simulate_netlist(
            nl_rst,
            mode="seq",
            cycles=10,
            reset_cycles=1,
            vectors=[{"RST_N": 1}] * 3 + [{"RST_N": 0}] + [{"RST_N": 1}] * 6,
            check_self_start=True,
        )
        self.assertIsNone(r_dyn["cycle_info"]["period"])
        self.assertEqual(r_dyn["cycle_info"].get("inconclusive_reason"), "varying_reset_inputs")
        self.assertFalse(r_dyn["self_start"]["checked"])

    def test_r18_p0_04_when_inputs_contiguous_default_blocks_interleaved_cheating(self):
        sid = "ut_r18_p04_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        nl = TestRound18SimulatorTimingAndLoopGuards._make_lab6_mux_seq_gen()
        app._execute_tool("simulate_netlist", {"netlist": nl, "cycles": 8}, sess)
        sess["task_requirements"] = {"required_output_sequences": ["10001000"]}

        # Interleaved x=0,1,0,1 produces Y="0110001001100010" (NEVER contains continuous "10001000"!)
        interleaved_vecs = [{"x": i % 2} for i in range(16)]
        res_contig, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 16,
                "vectors": interleaved_vecs,
                "assertions": [{"type": "output_sequence", "output": "Y", "expected": "10001000", "when_inputs": {"X": 1}, "contains": False}],
            },
            sess,
        )
        self.assertFalse(res_contig["ok"], res_contig)
        self.assertEqual(res_contig["spec_check"]["results"][0]["status"], "INCONCLUSIVE")
        self.assertEqual(sess.get("verified_output_sequences", {}).get(app._canonical_netlist_fp(nl), []), [])

        # Explicit sampling="filtered" passes the filtered assertion itself, YET CANNOT satisfy continuous required_output_sequences!
        res_filt, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 16,
                "vectors": interleaved_vecs,
                "assertions": [{"type": "output_sequence", "output": "Y", "expected": "10001000", "when_inputs": {"X": 1}, "sampling": "filtered", "contains": False}],
            },
            sess,
        )
        self.assertFalse(res_filt["ok"], res_filt)
        self.assertEqual(sess.get("verified_output_sequences", {}).get(app._canonical_netlist_fp(nl), []), [])

        # Genuine contiguous block x=1 for 8 cycles satisfies required sequence and records structured evidence!
        sess["task_requirements"] = {"required_output_sequences": ["11001010"]}
        res_ok, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 16,
                "vectors": [{"x": 0}] * 8 + [{"x": 1}] * 8,
                "assertions": [{"type": "output_sequence", "output": "Y", "expected": "11001010", "when_inputs": {"x": 1}, "contains": False}],
            },
            sess,
        )
        self.assertTrue(res_ok["ok"], res_ok)
        ev_recs = app._get_scoped_pos_list(sess.get("verified_output_sequence_evidence"), sess, app._canonical_netlist_fp(nl))
        self.assertTrue(any(e.get("expected") == "11001010" and e.get("sampling") == "contiguous" and e.get("matched_run_ticks") == list(range(8, 16)) for e in ev_recs))

    def test_r18_p1_01_02_when_inputs_normalization_and_offset_inconclusive(self):
        lv_mod = app._import_logic_verifier()
        nl = TestRound18SimulatorTimingAndLoopGuards._make_lab6_mux_seq_gen()
        r = simulator.simulate_netlist(nl, mode="seq", cycles=8, reset_cycles=1, vectors=[{"x": 1}] * 8)

        # True/1/"1" all normalize identically and PASS; 2/"abc" fail precheck AND direct eval param_error!
        for val in (True, 1, "1"):
            sc = lv_mod.evaluate_spec_assertions(r, [{"type": "output_sequence", "output": "Y", "expected": "11001010", "when_inputs": {"X": val}, "contains": False}])
            self.assertEqual(sc["status"], "SPEC_PASS", (val, sc))
        for bad_val in (2, "abc"):
            pre = lv_mod.precheck_spec_assertions(nl, [{"type": "output_sequence", "output": "Y", "expected": "11001010", "when_inputs": {"X": bad_val}}])
            self.assertFalse(pre["ok"])
            sc_bad = lv_mod.evaluate_spec_assertions(r, [{"type": "output_sequence", "output": "Y", "expected": "11001010", "when_inputs": {"X": bad_val}}])
            self.assertEqual(sc_bad["status"], "SPEC_FAIL")
            self.assertTrue(sc_bad["results"][0].get("param_error"))

        # offset out-of-bounds & direct invalid offset (-1, True)
        for off in (8, 9):
            sc_off = lv_mod.evaluate_spec_assertions(r, [{"type": "output_sequence", "output": "Y", "expected": "0", "offset": off}])
            self.assertEqual(sc_off["results"][0]["status"], "INCONCLUSIVE", sc_off)
        for bad_off in (-1, True):
            sc_bo = lv_mod.evaluate_spec_assertions(r, [{"type": "output_sequence", "output": "Y", "expected": "1", "offset": bad_off}])
            self.assertEqual(sc_bo["status"], "SPEC_FAIL")
            self.assertTrue(sc_bo["results"][0].get("param_error"))

        # Obligation canonicalization: failing when_inputs={"X": True} is cleared by passing when_inputs={"x": 1}!
        sid = "ut_r18_norm_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._execute_tool("simulate_netlist", {"netlist": nl, "cycles": 8}, sess)
        f1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"cycles": 8, "vectors": [{"x": 1}] * 8, "assertions": [{"type": "output_sequence", "output": "Y", "expected": "00000000", "when_inputs": {"X": True}, "contains": False}]},
            sess,
        )
        self.assertFalse(f1["ok"])
        self.assertEqual(len(sess["session_failed_obligations"]), 1)
        # Canonicalized obligation matches {"x": 1} identically
        ob0 = sess["session_failed_obligations"][0]
        ok_cov, _, _ = app._assertion_covers_obligation(
            ob0,
            [{"type": "output_sequence", "output": "Y", "expected": "00000000", "when_inputs": {"x": 1}, "contains": False}],
            set(),
        )
        self.assertTrue(ok_cov)

    def test_r18_p1_03_04_07_closing_transition_initial_sample_vector_layout_and_snapshots(self):
        lv_mod = app._import_logic_verifier()
        # P1-03: 74HC191 2-stage async cascade at cycles=16 MUST observe U1:15->0 => U2 +1!
        nl_cas = self._make_hc191_cascade(sync=False)
        for cyc, exp_trigs in ((16, 1), (256, 16)):
            r_c = simulator.simulate_netlist(nl_cas, mode="seq", cycles=cyc, reset_cycles=0)
            sc = lv_mod.evaluate_spec_assertions(
                r_c, [{"type": "cross_transition", "source": "U1", "target": "U2", "from": 15, "to": 0, "expect_delta": 1, "mod": 16}]
            )
            self.assertEqual(sc["status"], "SPEC_PASS", (cyc, sc))
            self.assertEqual(sc["results"][0]["matched_triggers"], exp_trigs)

        # P1-04: initial_state BEFORE first explicit rising edge on 74HC74!
        nl_dff = {
            "title": "DFF_InitSample",
            "components": [{"id": "U1A", "chip": "74HC74", "unit": "A"}],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
                {"name": "D", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Q", "net": "Q"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1A.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N"]},
                {"name": "D", "nodes": ["D", "U1A.D"]},
                {"name": "Q", "nodes": ["U1A.Q"]},
            ],
        }
        r_dff = simulator.simulate_netlist(nl_dff, mode="seq", cycles=1, reset_cycles=1, vectors=[{"CLK": 1, "D": 1}])
        sc_init = lv_mod.evaluate_spec_assertions(
            r_dff,
            [
                {"type": "reset_state", "expected": {"U1A": "0"}},
                {"type": "initial_state", "expected": {"U1A": "0"}},
            ],
        )
        self.assertEqual(sc_init["status"], "SPEC_PASS", sc_init)

        # P1-07 + P2-01: explicit vector_layout="run_only" vs "reset_and_run" + transition_snapshots run_tick/cycle!
        nl_l6 = TestRound18SimulatorTimingAndLoopGuards._make_lab6_mux_seq_gen()
        vecs9 = [{"x": 0}] + [{"x": 1}] * 8
        r_ro = simulator.simulate_netlist(nl_l6, mode="seq", cycles=8, reset_cycles=1, vectors=vecs9, vector_layout="run_only")
        r_rr = simulator.simulate_netlist(nl_l6, mode="seq", cycles=8, reset_cycles=1, vectors=vecs9, vector_layout="reset_and_run")
        self.assertEqual(r_ro["vector_layout_used"], "run_only")
        self.assertEqual(r_ro["run_vector_start"], 0)
        self.assertEqual(r_ro["unused_vector_count"], 1)
        self.assertEqual(r_ro["sequences"]["Y"][0], "0")  # x=0 at run tick 0!
        self.assertEqual(r_rr["vector_layout_used"], "reset_and_run")
        self.assertEqual(r_rr["run_vector_start"], 1)
        self.assertEqual(r_rr["unused_vector_count"], 0)
        self.assertEqual(r_rr["sequences"]["Y"], "11001010")
        self.assertEqual(r_rr["transition_snapshots"][0]["run_tick"], 0)
        self.assertEqual(r_rr["transition_snapshots"][0]["cycle"], 1)

    def test_r18_p1_05_06_p2_02_alias_cleanup_reasoning_continuity_and_slotted_notice(self):
        # P2-02: Slotted stage_progress notice is NEVER evicted by 15 ordinary notices!
        r_v = {"view": app._init_run_view("t_p202")}
        app._apply_event_to_run_view(r_v, "notice", {"level": "info", "slot": "stage_progress", "message": "工程进度（第 1 轮）"})
        for idx_n in range(15):
            app._apply_event_to_run_view(r_v, "notice", {"level": "warn", "message": f"普通提醒 {idx_n}"})
        slotted = [n for n in r_v["view"]["notices"] if n.get("slot") == "stage_progress"]
        self.assertEqual(len(slotted), 1)
        self.assertEqual(slotted[0]["message"], "工程进度（第 1 轮）")

        # P2-03: Waveform SVG header clearly separates run cycles and reset cycles
        svg_mod = app._import_svg_renderer()
        svg_txt = svg_mod.render_waveform_svg({"CLK": [0, 0, 0, 1], "Y": [0, 0, 1, 1]}, meta={"cycles": 1, "reset_cycles": 1})
        self.assertIn("1 运行周期 + 1 复位周期", svg_txt)

        # P1-06: Mutated round resets streak to 0 (never 1!), and EMPTY round breaks continuity!
        sid = "ut_r18_p106_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        same_think = (
            "First let us inspect the counter and mux wiring carefully across both x=0 and x=1 modes. "
            "Next we verify each control pin against the physical datasheet including CLR_N, LD_N, ENP, and ENT. "
            "Finally we compare the observed output bits against the target sequence before deciding our next edit."
        )
        patch1 = json.dumps({
            "title": "MutCont",
            "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "add_inputs": [{"name": "A", "kind": "signal"}],
            "add_outputs": [{"name": "Y", "net": "Y"}],
            "connect": [{"net": "A", "nodes": ["A", "U1A.A"]}, {"net": "Y", "nodes": ["U1A.Y"]}],
            "auto_sim": False,
        })
        replies = [
            # R1: Mutates draft with same_think -> streak MUST stay 0 (not 1!)
            TestRound12RuntimeControls._make_sse_response(reasoning=same_think, reasoning_tokens=100, tool_calls=[{"index": 0, "id": "m1", "function": {"name": "patch_netlist", "arguments": patch1}}]),
            # R2: Readonly with same_think -> streak becomes 1 (NOT 2, so identical_reasoning_repeat MUST be False!)
            TestRound12RuntimeControls._make_sse_response(reasoning=same_think, reasoning_tokens=100, tool_calls=[{"index": 0, "id": "m2", "function": {"name": "lookup_chip", "arguments": '{"query":"74HC00"}'}}]),
            # R3: EMPTY reasoning round -> breaks continuity (streak resets to 0!)
            TestRound12RuntimeControls._make_sse_response(reasoning="", reasoning_tokens=0, tool_calls=[{"index": 0, "id": "m3", "function": {"name": "lookup_chip", "arguments": '{"query":"74HC08"}'}}]),
            # R4: HEALTHY with same_think -> streak becomes 1 (NOT 2, because R3 broke continuity!)
            TestRound12RuntimeControls._make_sse_response(reasoning=same_think, reasoning_tokens=100, tool_calls=[{"index": 0, "id": "m4", "function": {"name": "lookup_chip", "arguments": '{"query":"74HC32"}'}}]),
            TestRound12RuntimeControls._make_sse_response(content="检查完毕，请问需要继续吗？", reasoning="Done.", reasoning_tokens=20),
        ]
        run_obj, _ = TestRound12RuntimeControls._run_worker(self, sess=sess, user_message="测试连续性", replies=replies)
        self.assertEqual(run_obj["status"], "completed", run_obj)
        self.assertGreaterEqual(len(sess["round_telemetry"]), 4)
        for r_i in range(4):
            self.assertFalse(sess["round_telemetry"][r_i].get("identical_reasoning_repeat"), f"Round {r_i+1} falsely flagged identical_reasoning_repeat")

        # P1-05: force_refresh=True succeeding after an earlier failed readonly call clears ALL aliases (K0 & K1)!
        sid2 = "ut_r18_p105_" + uuid.uuid4().hex[:8]
        sess2 = app._get_session(sid2)
        self.addCleanup(app._delete_session, sid2)
        nl_inv = {
            "title": "AliasInv",
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "inputs": [{"name": "A", "kind": "signal"}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [{"name": "A", "nodes": ["A", "U1A.A"]}, {"name": "Y", "nodes": ["U1A.Y"]}],
        }
        app._execute_tool("simulate_netlist", {"netlist": nl_inv, "mode": "comb"}, sess2)
        orig_exec = app._execute_tool
        call_cnt = {"n": 0}
        def _flaky_sim(name, args, s, **kw):
            if name == "simulate_netlist":
                call_cnt["n"] += 1
                if call_cnt["n"] == 1:
                    # Simulate R1 failure that mutates session_failed_obligations (creating K0 & K1 aliases!)
                    s["session_failed_obligations"] = [{"sig": "tmp_ob", "type": "period"}]
                    return ({"ok": False, "code": "SPEC_FAIL", "error": "transient mismatch"}, None, {"ok": False, "summary": "fail", "progress": False})
                # R2 force_refresh=True succeeds AND clears obligations (state returns to K0!)
                s["session_failed_obligations"] = []
                return ({"ok": True, "simulated": True, "mode": "combinational"}, None, {"ok": True, "summary": "ok", "progress": True})
            return orig_exec(name, args, s, **kw)
        sim_a = '{"mode": "comb"}'
        sim_a_ref = '{"mode": "comb", "force_refresh": true}'
        replies2 = [
            TestRound12RuntimeControls._make_sse_response(reasoning="R1 fail creating K0+K1 aliases.", reasoning_tokens=30, tool_calls=[{"index": 0, "id": "a1", "function": {"name": "simulate_netlist", "arguments": sim_a}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="R2 force_refresh succeeds -> clears BOTH K0 & K1!", reasoning_tokens=30, tool_calls=[{"index": 0, "id": "a2", "function": {"name": "simulate_netlist", "arguments": sim_a_ref}}]),
            TestRound12RuntimeControls._make_sse_response(reasoning="R3 repeat under K0 -> must hit DUPLICATE_READ (NOT stale DUPLICATE_FAILED_CALL)!", reasoning_tokens=30, tool_calls=[{"index": 0, "id": "a3", "function": {"name": "simulate_netlist", "arguments": sim_a}}]),
            TestRound12RuntimeControls._make_sse_response(content="已验证完成，请问是否出图？", reasoning="Done.", reasoning_tokens=20),
        ]
        with patch.object(app, "_execute_tool", side_effect=_flaky_sim):
            run2, payloads2 = TestRound12RuntimeControls._run_worker(self, sess=sess2, user_message="测试别名清理", replies=replies2)
        self.assertEqual(run2["status"], "completed", run2)
        tool_msgs = [json.loads(m["content"]) for m in payloads2[-1]["messages"] if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 3)
        self.assertNotEqual(tool_msgs[2].get("code"), "DUPLICATE_FAILED_CALL")
        self.assertEqual(tool_msgs[2].get("code"), "DUPLICATE_READ")

    def test_r18_independent_reference_fsm_differential_all_6_seq_chips(self):
        """Independent datasheet-derived reference FSM differentially verifying all 6 sequential chips."""
        # 1. 74HC74 D-FF (exhaustive over q, D, PRE_N, CLR_N, clk_rise)
        nl_74 = {
            "title": "Ref74",
            "components": [{"id": "U1", "chip": "74HC74", "unit": "A"}],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "D", "kind": "signal", "default": 0},
                {"name": "PRE_N", "kind": "signal", "default": 1},
                {"name": "CLR_N", "kind": "signal", "default": 1},
            ],
            "outputs": [{"name": "Q", "net": "Q"}, {"name": "Q_N", "net": "Q_N"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "D", "nodes": ["D", "U1.D"]},
                {"name": "PRE_N", "nodes": ["PRE_N", "U1.PRE_N"]},
                {"name": "CLR_N", "nodes": ["CLR_N", "U1.CLR_N"]},
                {"name": "Q", "nodes": ["U1.Q"]},
                {"name": "Q_N", "nodes": ["U1.Q_N"]},
            ],
        }
        cn74 = simulator._CompiledNetlist(nl_74)
        for q0 in (0, 1):
            for d in (0, 1):
                for pre_n in (0, 1):
                    for clr_n in (0, 1):
                        if pre_n == 0 and clr_n == 0:
                            continue  # Both active simultaneously is undefined/both-high special case
                        s74 = simulator._Simulator(cn74)
                        s74.state["U1"]["q"] = q0
                        s74.settle({"CLK": 0, "D": d, "PRE_N": pre_n, "CLR_N": clr_n})
                        s74._capture_clk_levels()
                        s74.apply_explicit_step({"CLK": 1, "D": d, "PRE_N": pre_n, "CLR_N": clr_n}, ["CLK"])
                        exp_q = 1 if pre_n == 0 else (0 if clr_n == 0 else d)
                        self.assertEqual(s74.read_outputs()["Q"], exp_q, (q0, d, pre_n, clr_n))
                        self.assertEqual(s74.read_outputs()["Q_N"], 1 - exp_q)

        # 2. 74HC161 Sync 4-bit counter (all 16 states x key control combinations + RCO)
        nl_161 = {
            "title": "Ref161",
            "components": [{"id": "U1", "chip": "74HC161", "unit": "A"}],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "CLR_N", "kind": "signal", "default": 1},
                {"name": "LD_N", "kind": "signal", "default": 1},
                {"name": "ENP", "kind": "signal", "default": 1},
                {"name": "ENT", "kind": "signal", "default": 1},
                *[{"name": f"D{i}", "kind": "signal", "default": 0} for i in range(4)],
            ],
            "outputs": [
                *[{"name": f"Q{i}", "net": f"Q{i}"} for i in range(4)],
                {"name": "RCO", "net": "RCO"},
            ],
            "nets": [
                *[{"name": nm, "nodes": [nm, f"U1.{nm}"]} for nm in ("CLK", "CLR_N", "LD_N", "ENP", "ENT", "D0", "D1", "D2", "D3")],
                *[{"name": f"Q{i}", "nodes": [f"U1.Q{i}"]} for i in range(4)],
                {"name": "RCO", "nodes": ["U1.RCO"]},
            ],
        }
        cn161 = simulator._CompiledNetlist(nl_161)
        for q0 in range(16):
            for clr_n, ld_n, enp, ent, dval in ((0, 1, 1, 1, 5), (1, 0, 0, 0, 11), (1, 1, 1, 1, 0), (1, 1, 1, 0, 0), (1, 1, 0, 1, 0)):
                s161 = simulator._Simulator(cn161)
                s161.state["U1"]["bits"] = [(q0 >> i) & 1 for i in range(4)]
                iv0 = {"CLK": 0, "CLR_N": clr_n, "LD_N": ld_n, "ENP": enp, "ENT": ent, **{f"D{i}": (dval >> i) & 1 for i in range(4)}}
                s161.settle(iv0)
                s161._capture_clk_levels()
                iv1 = dict(iv0, CLK=1)
                s161.apply_explicit_step(iv1, ["CLK"])
                exp_q = 0 if clr_n == 0 else (dval if ld_n == 0 else ((q0 + 1) & 0xF if (enp and ent) else q0))
                out = s161.read_outputs()
                act_q = sum(out[f"Q{i}"] << i for i in range(4))
                self.assertEqual(act_q, exp_q, (q0, clr_n, ld_n, enp, ent, dval))
                self.assertEqual(out["RCO"], 1 if (exp_q == 15 and ent == 1) else 0)

        # 3. 74HC191 Up/Down counter (all 16 states x LOAD_N, CTEN_N, D_U + MAX_MIN + RCO_N)
        nl_191 = {
            "title": "Ref191",
            "components": [{"id": "U1", "chip": "74HC191", "unit": "A"}],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "LOAD_N", "kind": "signal", "default": 1},
                {"name": "CTEN_N", "kind": "signal", "default": 0},
                {"name": "D_U", "kind": "signal", "default": 0},
                *[{"name": f"D{i}", "kind": "signal", "default": 0} for i in range(4)],
            ],
            "outputs": [
                *[{"name": f"Q{i}", "net": f"Q{i}"} for i in range(4)],
                {"name": "MAX_MIN", "net": "MAX_MIN"},
                {"name": "RCO_N", "net": "RCO_N"},
            ],
            "nets": [
                *[{"name": nm, "nodes": [nm, f"U1.{nm}"]} for nm in ("CLK", "LOAD_N", "CTEN_N", "D_U", "D0", "D1", "D2", "D3")],
                *[{"name": f"Q{i}", "nodes": [f"U1.Q{i}"]} for i in range(4)],
                {"name": "MAX_MIN", "nodes": ["U1.MAX_MIN"]},
                {"name": "RCO_N", "nodes": ["U1.RCO_N"]},
            ],
        }
        cn191 = simulator._CompiledNetlist(nl_191)
        for q0 in range(16):
            for load_n, cten_n, d_u, dval in ((0, 1, 0, 9), (1, 0, 0, 0), (1, 0, 1, 0), (1, 1, 0, 0)):
                s191 = simulator._Simulator(cn191)
                s191.state["U1"]["bits"] = [(q0 >> i) & 1 for i in range(4)]
                iv0 = {"CLK": 0, "LOAD_N": load_n, "CTEN_N": cten_n, "D_U": d_u, **{f"D{i}": (dval >> i) & 1 for i in range(4)}}
                s191.settle(iv0)
                s191._capture_clk_levels()
                pre_q = dval if load_n == 0 else q0
                pre_mm = 1 if ((d_u == 0 and pre_q == 15) or (d_u == 1 and pre_q == 0)) else 0
                pre_rco_n = 0 if (pre_mm == 1 and cten_n == 0) else 1  # CLK=0
                out0 = s191.read_outputs()
                self.assertEqual(out0["MAX_MIN"], pre_mm)
                self.assertEqual(out0["RCO_N"], pre_rco_n)
                s191.apply_explicit_step(dict(iv0, CLK=1), ["CLK"])
                exp_q = dval if load_n == 0 else (q0 if cten_n == 1 else ((q0 - 1) & 0xF if d_u == 1 else (q0 + 1) & 0xF))
                out1 = s191.read_outputs()
                act_q = sum(out1[f"Q{i}"] << i for i in range(4))
                self.assertEqual(act_q, exp_q, (q0, load_n, cten_n, d_u, dval))
                self.assertEqual(out1["RCO_N"], 1)  # CLK=1 -> RCO_N always HIGH!

        # 4. 74HC194 Universal shift register (hold, shift-right, shift-left, parallel load, async clear)
        nl_194 = {
            "title": "Ref194",
            "components": [{"id": "U1", "chip": "74HC194", "unit": "A"}],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "CLR_N", "kind": "signal", "default": 1},
                {"name": "S1", "kind": "signal", "default": 0},
                {"name": "S0", "kind": "signal", "default": 0},
                {"name": "DSR", "kind": "signal", "default": 0},
                {"name": "DSL", "kind": "signal", "default": 0},
                *[{"name": f"D{i}", "kind": "signal", "default": 0} for i in range(4)],
            ],
            "outputs": [{"name": f"Q{i}", "net": f"Q{i}"} for i in range(4)],
            "nets": [
                *[{"name": nm, "nodes": [nm, f"U1.{nm}"]} for nm in ("CLK", "CLR_N", "S1", "S0", "DSR", "DSL", "D0", "D1", "D2", "D3")],
                *[{"name": f"Q{i}", "nodes": [f"U1.Q{i}"]} for i in range(4)],
            ],
        }
        cn194 = simulator._CompiledNetlist(nl_194)
        for q0 in (0b0000, 0b1010, 0b0110, 0b1111):
            for clr_n, s1, s0, dsr, dsl, dval in ((0, 1, 1, 1, 1, 0b1010), (1, 0, 0, 1, 1, 0), (1, 0, 1, 1, 0, 0), (1, 1, 0, 0, 1, 0), (1, 1, 1, 0, 0, 0b1101)):
                s194 = simulator._Simulator(cn194)
                # Note: 74HC194 internal bit order Q0..Q3 (Q0 is left/MSB end for shift right DSR->Q0->Q1->Q2->Q3)
                qbits = [(q0 >> i) & 1 for i in range(4)]
                s194.state["U1"]["bits"] = list(qbits)
                iv0 = {"CLK": 0, "CLR_N": clr_n, "S1": s1, "S0": s0, "DSR": dsr, "DSL": dsl, **{f"D{i}": (dval >> i) & 1 for i in range(4)}}
                s194.settle(iv0)
                s194._capture_clk_levels()
                s194.apply_explicit_step(dict(iv0, CLK=1), ["CLK"])
                if clr_n == 0:
                    exp_bits = [0, 0, 0, 0]
                elif (s1, s0) == (0, 0):
                    exp_bits = list(qbits)
                elif (s1, s0) == (0, 1):
                    exp_bits = [dsr, qbits[0], qbits[1], qbits[2]]
                elif (s1, s0) == (1, 0):
                    exp_bits = [qbits[1], qbits[2], qbits[3], dsl]
                else:
                    exp_bits = [(dval >> i) & 1 for i in range(4)]
                out = s194.read_outputs()
                self.assertEqual([out[f"Q{i}"] for i in range(4)], exp_bits, (q0, clr_n, s1, s0, dsr, dsl, dval))

        # 5. 74HC573 Transparent Latch (transparent LE=1, latched LE=0, Hi-Z OE_N=1)
        nl_573 = {
            "title": "Ref573",
            "components": [{"id": "U1", "chip": "74HC573", "unit": "A"}],
            "inputs": [
                {"name": "LE", "kind": "signal", "default": 0},
                {"name": "OE_N", "kind": "signal", "default": 0},
                *[{"name": f"D{i}", "kind": "signal", "default": 0} for i in range(8)],
            ],
            "outputs": [{"name": f"Q{i}", "net": f"Q{i}"} for i in range(8)],
            "nets": [
                {"name": "LE", "nodes": ["LE", "U1.LE"]},
                {"name": "OE_N", "nodes": ["OE_N", "U1.OE_N"]},
                *[{"name": f"D{i}", "nodes": [f"D{i}", f"U1.D{i}"]} for i in range(8)],
                *[{"name": f"Q{i}", "nodes": [f"U1.Q{i}"]} for i in range(8)],
            ],
        }
        cn573 = simulator._CompiledNetlist(nl_573)
        s573 = simulator._Simulator(cn573)
        for dval in (0x00, 0xA5, 0x5A, 0xFF):
            s573.settle({"LE": 1, "OE_N": 0, **{f"D{i}": (dval >> i) & 1 for i in range(8)}})
            out_tr = s573.read_outputs()
            self.assertEqual(sum(out_tr[f"Q{i}"] << i for i in range(8)), dval)
            # Latch LE=0 and invert D -> outputs MUST hold dval!
            inv_d = dval ^ 0xFF
            s573.settle({"LE": 0, "OE_N": 0, **{f"D{i}": (inv_d >> i) & 1 for i in range(8)}})
            out_lat = s573.read_outputs()
            self.assertEqual(sum(out_lat[f"Q{i}"] << i for i in range(8)), dval)
            # OE_N=1 -> Hi-Z ('Z') on all outputs!
            s573.settle({"LE": 0, "OE_N": 1, **{f"D{i}": (inv_d >> i) & 1 for i in range(8)}})
            out_z = s573.read_outputs()
            self.assertTrue(all(out_z[f"Q{i}"] == "Z" for i in range(8)))

        # 6. 74HC374 Edge-triggered Octal D-FF (CLK rising capture + hold + Hi-Z OE_N=1)
        nl_374 = {
            "title": "Ref374",
            "components": [{"id": "U1", "chip": "74HC374", "unit": "A"}],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "OE_N", "kind": "signal", "default": 0},
                *[{"name": f"D{i}", "kind": "signal", "default": 0} for i in range(8)],
            ],
            "outputs": [{"name": f"Q{i}", "net": f"Q{i}"} for i in range(8)],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "OE_N", "nodes": ["OE_N", "U1.OE_N"]},
                *[{"name": f"D{i}", "nodes": [f"D{i}", f"U1.D{i}"]} for i in range(8)],
                *[{"name": f"Q{i}", "nodes": [f"U1.Q{i}"]} for i in range(8)],
            ],
        }
        cn374 = simulator._CompiledNetlist(nl_374)
        s374 = simulator._Simulator(cn374)
        for dval in (0x3C, 0xC3, 0xF0):
            iv0 = {"CLK": 0, "OE_N": 0, **{f"D{i}": (dval >> i) & 1 for i in range(8)}}
            s374.apply_explicit_step(iv0, ["CLK"])
            s374.apply_explicit_step(dict(iv0, CLK=1), ["CLK"])
            out_c = s374.read_outputs()
            self.assertEqual(sum(out_c[f"Q{i}"] << i for i in range(8)), dval)
            # Change D while CLK=1 -> MUST hold dval!
            s374.apply_explicit_step({"CLK": 1, "OE_N": 0, **{f"D{i}": ((dval ^ 0xFF) >> i) & 1 for i in range(8)}}, ["CLK"])
            out_h = s374.read_outputs()
            self.assertEqual(sum(out_h[f"Q{i}"] << i for i in range(8)), dval)
            # OE_N=1 -> Hi-Z ('Z')!
            s374.apply_explicit_step({"CLK": 1, "OE_N": 1, **{f"D{i}": 0 for i in range(8)}}, ["CLK"])
            out_z = s374.read_outputs()
            self.assertTrue(all(out_z[f"Q{i}"] == "Z" for i in range(8)))

    def test_r18_deadlock_free_lab6_replay_and_incremental_obligations(self):
        """Replays exact s_klrtbnca.json Lab 6 deadlock scenario:
        1) rev 3 broken wiring fails output_sequence(when_inputs={x:0});
        2) rev 4 fixes wiring and passes both output_sequences under varying_inputs while period=8 & self_start are INCONCLUSIVE
           -> incremental clearing retires rev 3's output_sequence debt, and INCONCLUSIVE never locks permanent debt;
        3) even if model ALSO runs static period=8 (genuine FAIL: actual=16), correcting to period=16 + self_start=true
           cleanly supersedes period=8 and allows render_schematic() to succeed;
        4) anti-cheating preserved: a broken circuit with smaller period (e.g. 4 < 8) STILL cannot clear period=8!"""
        sid = "ut_r18_dlf_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        sess["task_requirements"] = {
            "display_required": False,
            "requires_seg7": False,
            "requires_self_start": True,
            "requires_output_sequence": True,
            "required_output_sequences": ["01100011", "11001010"],
            "revision": 1,
        }
        # Step 1: broken rev 3 (U2.I2 tied to GND instead of INVX)
        import copy as _copy
        nl_broken = _copy.deepcopy(TestRound18SimulatorTimingAndLoopGuards._make_lab6_mux_seq_gen())
        for net in nl_broken["nets"]:
            if net["name"] == "INVX":
                net["nodes"] = [n for n in net["nodes"] if n != "U2.I2"]
            elif net["name"] == "GND":
                net["nodes"].append("U2.I2")
        r_b, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_broken,
                "cycles": 16,
                "vectors": [{"x": 0}] * 16,
                "assertions": [{"type": "output_sequence", "output": "Y", "expected": "01100011", "when_inputs": {"x": 0}, "contains": False}],
            },
            sess,
        )
        self.assertFalse(r_b["ok"])
        self.assertEqual(len(sess["session_failed_obligations"]), 1)

        # Step 2: fixed rev 4 with toggling output-only x + mistaken period=8 + self_start=true
        # Because x ONLY drives the 74HC151 output MUX (not U1 state transitions), the state machine IS autonomous:
        # both output_sequences PASS, self_start PASSES (16/16 exhaustive!), and period=8 genuinely FAILS (actual=16)!
        nl_fixed = TestRound18SimulatorTimingAndLoopGuards._make_lab6_mux_seq_gen()
        r_mix, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_fixed,
                "cycles": 16,
                "vectors": [{"x": 0}] * 8 + [{"x": 1}] * 8,
                "assertions": [
                    {"type": "output_sequence", "output": "Y", "expected": "01100011", "when_inputs": {"x": 0}, "contains": False},
                    {"type": "output_sequence", "output": "Y", "expected": "11001010", "when_inputs": {"x": 1}, "contains": False},
                    {"type": "period", "expected": 8},
                    {"type": "self_start", "expected": True},
                ],
            },
            sess,
        )
        self.assertFalse(r_mix["ok"])
        res_mix = r_mix["spec_check"]["results"]
        self.assertEqual(res_mix[0]["status"], "PASS")
        self.assertEqual(res_mix[1]["status"], "PASS")
        self.assertEqual(res_mix[2]["status"], "FAIL")  # real actual=16 != 8!
        self.assertEqual(res_mix[3]["status"], "PASS")  # auto check_self_start + autonomous U1 -> 16/16 PASS!
        # Incremental clearing retired rev 3's output_sequence debt; only period=8 remains!
        self.assertEqual([ob["type"] for ob in sess["session_failed_obligations"]], ["period"])
        self.assertTrue(r_mix.get("blocking_obligations"))

        # Step 3: Model corrects mistaken period=8 to authentic free-running period=16 + self_start=true -> MUST PASS & RENDER!
        r_p16, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 16,
                "check_self_start": True,
                "vectors": [{"x": 0}] * 16,
                "assertions": [
                    {"type": "output_sequence", "output": "Y", "expected": "01100011"},
                    {"type": "period", "expected": 16},
                    {"type": "self_start", "expected": True},
                ],
            },
            sess,
        )
        self.assertTrue(r_p16["ok"], r_p16)
        self.assertEqual(sess["session_failed_obligations"], [])

        r_ren, _, _ = app._execute_tool("render_schematic", {}, sess)
        self.assertTrue(r_ren["ok"], r_ren)

        # Step 4: Replay exact s_balw719r.json Round 6 -> Round 7 happy path!
        # Model omits check_self_start on simulate_netlist with toggling output-only x -> auto check_self_start verifies 16/16
        # -> render_schematic succeeds on the VERY FIRST CALL!
        sid_hp = "ut_r18_hp_" + uuid.uuid4().hex[:8]
        sess_hp = app._get_session(sid_hp)
        self.addCleanup(app._delete_session, sid_hp)
        sess_hp["task_requirements"] = {
            "requires_self_start": True,
            "requires_output_sequence": True,
            "required_output_sequences": ["01100011", "11001010"],
        }
        r_hp_sim, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_fixed,
                "cycles": 16,
                "reset_cycles": 0,
                "vectors": [{"x": 0}] * 8 + [{"x": 1}] * 8,
                "assertions": [
                    {"type": "output_sequence", "output": "Y", "expected": "01100011", "when_inputs": {"x": 0}, "contains": False},
                    {"type": "output_sequence", "output": "Y", "expected": "11001010", "when_inputs": {"x": 1}, "contains": False},
                ],
            },
            sess_hp,
        )
        self.assertTrue(r_hp_sim["ok"], r_hp_sim)
        self.assertTrue(r_hp_sim["self_start"]["is_self_starting"])
        r_hp_ren, _, _ = app._execute_tool("render_schematic", {}, sess_hp)
        self.assertTrue(r_hp_ren["ok"], r_hp_ren)

        # Step 5: Anti-cheating check: smaller period (4 < 8) NEVER clears period=8!
        ok_cheat, _, _ = app._assertion_covers_obligation(
            {"sig": '{"expected": 8, "type": "period"}', "type": "period", "assertion": {"type": "period", "expected": 8}},
            [{"type": "period", "expected": 4}],
            set(),
            full_external_equiv=False,
            full_output_seq_equiv=False,
        )
        self.assertFalse(ok_cheat)


class TestRound181ObligationSafety(unittest.TestCase):
    def setUp(self):
        self.sid = "ut_ob_" + uuid.uuid4().hex[:10]
        self.session = app._get_session(self.sid)
        self.addCleanup(app._delete_session, self.sid)
        self.netlist = TestRound18SimulatorTimingAndLoopGuards._make_lab6_mux_seq_gen()
        self.sequence = {"type": "output_sequence", "output": "Y", "expected": "01100011", "contains": False}
        self.period = {"type": "period", "expected": 16}

    def simulate(self, assertions, cycles=16, **kwargs):
        return app._execute_tool("simulate_netlist", dict(netlist=self.netlist, cycles=cycles,
                                 assertions=assertions, **kwargs), self.session)[0]

    def render(self):
        return app._execute_tool("render_schematic", {}, self.session)[0]["ok"]

    def test_incremental_horizon_and_inconclusive_render_latch(self):
        self.assertFalse(self.simulate([self.sequence], vectors=[{"x": 1}] * 8 + [{"x": 0}] * 8)["ok"])
        for cycles in (8, 16):
            result = self.simulate([self.sequence, {"type": "self_start", "expected": True}], cycles,
                                   check_self_start=False,
                                   vectors=[{"x": 0}] * 8 + [{"x": 1}] * (cycles - 8))
            self.assertEqual([item["status"] for item in result["spec_check"]["results"]], ["PASS", "INCONCLUSIVE"])
            self.assertEqual(bool(self.session["session_failed_obligations"]), cycles == 8)
            self.assertEqual(any(self.session["failed_spec_assertions"].values()), cycles == 8)
            self.assertTrue(self.session["failed_spec_keys"])
            self.assertFalse(self.simulate([])["ok"])
            self.assertFalse(self.render())
        self.assertTrue(self.simulate([self.period])["ok"])
        self.assertTrue(self.render())

    def test_original_offset_cannot_be_replaced_by_later_match(self):
        shifted = dict(self.sequence, expected="11", offset=0)
        self.assertFalse(self.simulate([shifted])["ok"])
        self.assertFalse(self.simulate([dict(shifted, offset=1)])["ok"])
        self.assertTrue(self.session["session_failed_obligations"])

    def test_failed_branch_or_absent_period_cannot_upgrade(self):
        self.session["task_requirements"] = {"required_output_sequences": ["01100011", "11001010"]}
        self.simulate([dict(self.period, expected=8)])
        second = dict(self.sequence, expected="11001010")
        for assertions in ([self.period, self.sequence, second], [self.period, self.sequence]):
            self.assertFalse(self.simulate(assertions)["ok"])
            self.assertIn("period", [ob["type"] for ob in self.session["session_failed_obligations"]])
        self.simulate([second], vectors=[{"x": 1}] * 16)
        self.assertEqual([ob["type"] for ob in self.session["session_failed_obligations"]], ["period"])
        self.assertTrue(self.simulate([self.period])["ok"])

    def test_self_start_scoped_evidence_and_reload(self):
        self.session["task_requirements"] = {"requires_self_start": True}
        # Explicit check_self_start=False leaves self-start unverified -> render blocked
        self.assertTrue(self.simulate([self.sequence], check_self_start=False)["ok"])
        self.assertFalse(self.render())
        # Omitting check_self_start auto-enables self-start verification when requires_self_start=True -> render succeeds!
        self.assertTrue(self.simulate([self.sequence])["ok"])
        self.assertTrue(self.render())
        self.session["failed_spec_keys"] = [str(index) for index in range(40)]
        app._persist_session_snapshot(self.sid, app._snapshot_session(self.session))
        restored = app._load_session_from_disk(self.sid)
        for field in ("verified_self_start", "verified_output_sequences", "verified_output_sequence_evidence", "failed_spec_keys"):
            self.assertTrue(restored[field])
            self.assertEqual(restored[field], self.session[field])
        # When x actually controls counter state (x -> U1.ENP):
        nets = {net["name"]: net["nodes"] for net in self.netlist["nets"]}
        nets["VCC"].remove("U1.ENP")
        nets["x"].append("U1.ENP")
        # Toggling state-affecting x MUST mark non-autonomous (varying_inputs)!
        r_var_state = self.simulate([self.period], check_self_start=True, vectors=[{"x": 0}] * 8 + [{"x": 1}] * 8)
        self.assertEqual(r_var_state["cycle_info"].get("inconclusive_reason"), "varying_inputs")
        self.assertFalse(r_var_state["self_start"]["checked"])
        # Static x=1 only proves one of two control combinations -> render still blocked until x=0 is checked (and x=0 halts)!
        self.assertTrue(self.simulate([self.period], check_self_start=True, vectors=[{"x": 1}] * 16)["ok"])
        self.assertFalse(self.render())
        negative = {"type": "self_start", "expected": False}
        self.assertTrue(self.simulate([negative], check_self_start=True)["ok"])
        self.assertFalse(self.render())

    def test_partial_unknown_and_conflicting_conditions(self):
        verifier = app._import_logic_verifier()
        for flags in ({"has_unknown_states": True}, {"cycle_info": {"period": 16, "inconclusive_reason": "varying_inputs"}}):
            trace = {"cycle_info": {"period": 16}, **flags}
            self.assertEqual(verifier.evaluate_spec_assertions(trace, [self.period])["results"][0]["status"], "INCONCLUSIVE")
        self.assertFalse(app._assertion_covers_obligation(
            {"type": "period", "assertion": {"type": "period", "expected": 1}},
            [self.period, dict(self.sequence, expected="0")], set())[0])
        with self.assertRaises(ValueError):
            verifier.canonicalize_when_inputs({"x": 0, " X ": 1})
        for actual in (True, None):
            sim = {"self_start": {"checked": True, "exhaustive": False, "is_self_starting": actual, "fixed_controls": {}}}
            assertions = [{"type": "self_start", "expected": True}]
            check = verifier.evaluate_spec_assertions(sim, assertions)
            self.assertEqual(check["results"][0]["status"], "INCONCLUSIVE")
            self.assertFalse(app._record_verified_self_start_from_assertions(self.session, "fp", assertions, check, sim))

    def test_incremental_register_horizon(self):
        bounds = {"type": "reg_bounds", "reg": "U1", "min": 0, "max": 7}
        self.assertFalse(self.simulate([bounds])["ok"])
        self.assertFalse(self.simulate([bounds, self.period], cycles=8)["ok"])
        self.assertEqual(self.session["session_failed_obligations"][0]["min_cycles"], 16)
        self.assertTrue(any(self.session["failed_spec_assertions"].values()))

    def test_incremental_display_horizon(self):
        self.netlist = TestRound11ObservablesAcceptanceAndSpeed._make_mod10_with_seg7()
        display = {"type": "display_sequence", "expected": ["0", "1", "9"]}
        self.assertFalse(self.simulate([display])["ok"])
        passing = dict(display, expected=list("0123456789"))
        self.assertFalse(self.simulate([passing, dict(self.period, expected=10)], cycles=10)["ok"])
        self.assertTrue(self.session["session_failed_obligations"])
        self.assertTrue(any(self.session["failed_spec_assertions"].values()))

    def test_patch_sim_layout(self):
        args = {"add_components": self.netlist["components"], "add_inputs": self.netlist["inputs"],
                "add_outputs": self.netlist["outputs"], "validate": "sim", "cycles": 8,
                "connect": [{"net": net["name"], "nodes": net["nodes"]} for net in self.netlist["nets"]],
                "vectors": [{"x": 0}] * 8 + [{"x": 1}], "vector_layout": "run_only",
                "assertions": [self.sequence]}
        result = app._execute_tool("patch_netlist", args, self.session)[0]
        self.assertTrue(result["ok"], str(result)[:350])
        self.assertEqual(self.session["last_sim"]["vector_layout_used"], "run_only")
        self.assertTrue(self.session["verified_output_sequences"])

    def test_text_only_repeated_reasoning_recovers(self):
        replies = [TestRound12RuntimeControls._make_sse_response(
            reasoning=("Review the output waveform and the verification result. The first segment starts at zero "
                       "while the second begins with a high bit. I should compare both segments against their "
                       "corresponding control values before deciding which transition requires another simulation."),
            reasoning_tokens=120, content="系统已暂停，输入“继续”恢复。") for _ in range(12)]
        with patch.object(app, "_is_runtime_pause_banner", return_value=True):
            run, _ = TestRound12RuntimeControls._run_worker(self, sess=self.session, user_message="检查波形", replies=replies)
        self.assertEqual(run["terminal_event"]["payload"].get("stop_reason"), "identical_reasoning_loop")
        self.assertEqual(self.session["round_telemetry"][-1].get("termination_reason"), "identical_reasoning_loop")

    def test_power_rail_pins_never_pollute_self_start_fixed_controls(self):
        """Audit P0-01: Explicit U1.VCC/U2.VCC/U1.GND/U2.GND power pins MUST NOT leak output-only selector X into fixed_controls!"""
        nl_pwr = json.loads(json.dumps(self.netlist))
        for net in nl_pwr["nets"]:
            if net["name"] == "VCC":
                net["nodes"].extend(["U1.VCC", "U2.VCC"])
            elif net["name"] == "GND":
                net["nodes"].extend(["U1.GND", "U2.GND"])
        self.session["task_requirements"] = {"requires_self_start": True}
        r = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_pwr, "cycles": 16, "check_self_start": True, "vectors": [{"x": 0}] * 16, "assertions": [self.sequence]},
            self.session,
        )[0]
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.session["last_sim"]["self_start"]["fixed_controls"], {})
        self.assertTrue(self.render())

    def test_large_multi_counter_self_start_sampled_ok_never_deadlocks_render(self):
        """Audit P0-02: Multi-chip (>64 states) circuits where _probe_self_start is non-exhaustive with 0 trapped states must not deadlock render_schematic!"""
        nl_8bit = TestRound18AdversarialPhysicsClosure._make_hc191_cascade(sync=False)
        self.session["task_requirements"] = {"requires_self_start": True}
        r = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_8bit, "cycles": 260, "reset_cycles": 0, "check_self_start": True, "assertions": [{"type": "period", "expected": 256}]},
            self.session,
        )[0]
        self.assertTrue(r["ok"], r)
        self.assertFalse(self.session["last_sim"]["self_start"]["exhaustive"])
        self.assertEqual(self.session["last_sim"]["self_start"]["trapped_states"], {})
        self.assertTrue(self.render())

    def test_r182_four_controls_resistor_fanin_and_inconclusive_sampled_guards(self):
        """Closes Astra R18.2 audit (1 P0 + 2 P1):
        1) P0: 4 state controls cannot bypass self-start via 1 trivial load-0 combo;
        2) P1: series RES (dir='passive') bridges signal into register fan-in cleanly;
        3) P1: large-space sampled probe with inconclusive_states or states_checked==0 is rejected."""
        # 1) P0: 4-control 74HC161 (E->ENP, L->LD_N, A->D0, B->D1)
        nl_4c = {
            "title": "FourCtrl161",
            "components": [{"id": "U1", "chip": "74HC161", "unit": "A"}],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "E", "kind": "signal", "default": 0},
                {"name": "L", "kind": "signal", "default": 0},
                {"name": "A", "kind": "signal", "default": 0},
                {"name": "B", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D2", "U1.D3"]},
                {"name": "E", "nodes": ["E", "U1.ENP"]},
                {"name": "L", "nodes": ["L", "U1.LD_N"]},
                {"name": "A", "nodes": ["A", "U1.D0"]},
                {"name": "B", "nodes": ["B", "U1.D1"]},
                {"name": "Y", "nodes": ["U1.Q0"]},
            ],
        }
        self.session["task_requirements"] = {"requires_self_start": True}
        r4 = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_4c,
                "cycles": 16,
                "vectors": [{"E": 0, "L": 0, "A": 0, "B": 0}] * 16,
                "assertions": [{"type": "output_sequence", "output": "Y", "expected": "00000000", "contains": False}],
            },
            self.session,
        )[0]
        self.assertTrue(r4["ok"], r4)
        self.assertFalse(self.render())

        # 2) P1: series RES (dir='passive') between x and U1.ENP MUST be traced as state-control input!
        nl_res = {
            "title": "ResSeriesENP",
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "R1", "chip": "RES", "unit": "A"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "x", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Q0", "net": "Q0"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.LD_N", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "x", "nodes": ["x", "R1.P1"]},
                {"name": "ENP_N", "nodes": ["R1.P2", "U1.ENP"]},
                {"name": "Q0", "nodes": ["U1.Q0"]},
            ],
        }
        r_res = simulator.simulate_netlist(
            nl_res, mode="seq", cycles=16, reset_cycles=0, check_self_start=True, vectors=[{"x": 0}] * 8 + [{"x": 1}] * 8
        )
        self.assertIsNone(r_res["cycle_info"]["period"])
        self.assertEqual(r_res["cycle_info"].get("inconclusive_reason"), "varying_inputs")
        self.assertFalse(r_res["self_start"]["checked"])

        # 3) P1: large-space sampled probe with inconclusive_states or states_checked==0 MUST NOT certify verified_self_start!
        for bad_ss in (
            {"checked": True, "total_states": 256, "states_checked": 64, "exhaustive": False, "trapped_states": {}, "inconclusive_states": {"00110000": ["00110000"]}, "is_self_starting": None, "fixed_controls": {}},
            {"checked": True, "total_states": 256, "states_checked": 0, "exhaustive": False, "trapped_states": {}, "inconclusive_states": {}, "is_self_starting": None, "fixed_controls": {}},
        ):
            s_tmp: dict = {}
            self.assertFalse(app._record_verified_self_start_from_assertions(s_tmp, "fp_bad", [], {}, {"self_start": bad_ss}))


class TestRound19NoopCycleAndVectorDiagnostics(unittest.TestCase):
    def setUp(self):
        sid = "ut_r19_" + uuid.uuid4().hex[:10]
        self.sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        self.wire = {"connect": [{"net": "Y", "nodes": ["U1.Q"]}]}
        self.seq = {"type": "output_sequence", "output": "Y", "expected": "0000", "contains": False}
        result = self.patch(add_components=[{"id": "U1", "chip": "74HC74", "unit": "A"}],
                            set_inputs=[{"name": "CLK", "kind": "clock"}, {"name": "Data", "kind": "signal"}],
                            set_outputs=[{"name": "Y", "net": "Y"}], auto_sim=False,
                            connect=[{"net": "CLK", "nodes": ["CLK", "U1.CLK"]},
                                     {"net": "Data", "nodes": ["Data", "U1.D"]},
                                     {"net": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.PRE_N"]},
                                     *self.wire["connect"]])[0]
        self.assertTrue(result["erc_ok"], result)

    def patch(self, **args):
        return app._execute_tool("patch_netlist", args, self.sess)

    def worker(self, calls, empty=False):
        response = TestRound12RuntimeControls._make_sse_response
        replies = [response(reasoning="" if empty else f"Check step {idx}.", reasoning_tokens=1 if empty else 40,
                            tool_calls=[{"index": 0, "id": f"call{idx}", "function": {"name": name, "arguments": json.dumps(args)}}])
                   for idx, (name, args) in enumerate(calls)]
        replies.append(response(content="已核对，是否继续？", reasoning="Ask.", reasoning_tokens=30))
        return TestRound12RuntimeControls._run_worker(self, sess=self.sess, user_message="检查当前电路", replies=replies)

    @staticmethod
    def receipt(body):
        return next(json.loads(msg["content"]) for msg in reversed(body["messages"]) if msg["role"] == "tool")

    def test_noop_and_validation_only(self):
        for mode in ("erc", "none"):
            result, _, meta = self.patch(validate=mode, **self.wire)
            self.assertEqual(result["code"], "NOOP_PATCH")
            self.assertFalse(any(result[key] for key in ("ok", "applied", "changed")))
            self.assertFalse(meta["ok"] or meta["progress"])
            self.assertTrue(result["erc_ok"])
            self.assertEqual(result["patch_changed"]["updated_nets"], 0)
            self.assertEqual(result["mutation"]["status"], "NO_CHANGE")
        self.assertTrue(self.patch(validate="erc")[0]["ok"])
        sim = self.patch(validate="sim", cycles=4, assertions=[self.seq], **self.wire)[0]
        self.assertEqual(sim["patch_changed"]["updated_nets"], 0)
        self.assertIn("spec_check", sim)
        mixed = self.patch(connect=[*self.wire["connect"], {"net": "Z", "nodes": ["U1.Q_N"]}])[0]
        self.assertEqual(mixed["patch_changed"]["updated_nets"], 1)

    def test_noop_replay_and_sim(self):
        calls = [("patch_netlist", dict(self.wire, validate=mode)) for mode in ("none", "erc", "none")]
        calls.append(("patch_netlist", dict(self.wire, validate="sim", assertions=[self.seq], cycles=4)))
        _, bodies = self.worker(calls)
        self.assertEqual(self.receipt(bodies[1])["code"], "NOOP_PATCH")
        self.assertEqual(self.receipt(bodies[2])["code"], "DUPLICATE_FAILED_CALL")
        self.assertEqual(self.receipt(bodies[3])["previous_code"], "NOOP_PATCH")
        self.assertIn("spec_check", self.receipt(bodies[4]))

    def test_undriven_matching_port(self):
        result = self.patch(set_inputs=[{"name": "CLK", "kind": "clock"}, {"name": "DATA", "kind": "signal"}],
                            set_nets=[{"name": "Data", "nodes": ["U1.D"]}])[0]
        self.assertFalse(result["erc_ok"])
        noop = self.patch(**self.wire)[0]
        self.assertIn("CMOS输入无驱动源", noop["hint"])
        self.assertIn('{"net":"Data","nodes":["DATA"]}', noop["hint"])
        self.assertTrue(self.patch(connect=[{"net": "Data", "nodes": ["DATA"]}])[0]["erc_ok"])

    def test_vector_accounting(self):
        alias = simulator.simulate_netlist(self.sess["draft_netlist"], cycles=4, reset_cycles=1,
                                           vectors_include_reset=True, vectors=[])
        self.assertEqual(alias["vector_layout_warning"]["default_filled_run_ticks"], 4)
        zero_rc = simulator.simulate_netlist(self.sess["draft_netlist"], cycles=4, reset_cycles=0,
                                             vector_layout="reset_and_run", vectors=[{"Data": 1}] * 2)
        self.assertEqual(zero_rc["default_filled_run_ticks"], 2)
        self.assertNotIn("vector_layout_warning", zero_rc)
        for layout, count in (("auto", 4), ("run_only", 3), ("reset_and_run", 6), ("reset_and_run", 4), ("reset_and_run", 1)):
            result = simulator.simulate_netlist(self.sess["draft_netlist"], cycles=4, reset_cycles=2,
                                                vector_layout=layout, vectors=[{"Data": 1}] * count)
            missing = max(0, 4 - max(0, count - result["run_vector_start"]))
            self.assertEqual(result["default_filled_run_ticks"], missing)
            if layout == "reset_and_run" and count < 6:
                warning = result["vector_layout_warning"]
                self.assertEqual(warning["code"], "VECTOR_LAYOUT_MISMATCH")
                self.assertEqual(warning["required_vectors"], 6)
                self.assertEqual(warning["run_vectors_available"], max(0, count - 2))
                self.assertFalse(warning["has_hardware_reset_input"])
            else:
                self.assertNotIn("vector_layout_warning", result)

    def test_vector_warning_on_failure_and_replay(self):
        args = dict(cycles=4, reset_cycles=1, vectors=[{"Data": 1}] * 4, vectors_include_reset=True, assertions=[self.seq])
        _, bodies = self.worker([("simulate_netlist", args)] * 2)
        result, replay = map(self.receipt, bodies[1:3])
        self.assertFalse(result["ok"])
        self.assertEqual(result["default_filled_run_ticks"], 1)
        warning = result["vector_layout_warning"]
        self.assertIn(warning["message"], result["hint"])
        self.assertEqual(replay["code"], "DUPLICATE_FAILED_CALL")
        self.assertEqual(replay["vector_layout_warning"], warning)
        self.assertIn(warning["message"], bodies[2]["messages"][-1]["content"])

    def test_cycle_pause(self):
        for period in (2, 3):
            calls = [("lookup_chip", {"queries": [chip]}) for chip in ("74HC00", "74HC04", "74HC74")[:period]]
            run, bodies = self.worker(calls * 4)
            self.assertEqual(run["terminal_event"]["payload"].get("stop_reason"), "tool_cycle_loop")
            self.assertEqual(len(bodies), 4 * period - 1)
            tel = self.sess["round_telemetry"][-2 * period:]
            self.assertEqual([item["tool_cycle_streak"] for item in tel], list(range(1, 2 * period + 1)))
            self.assertTrue(all(item["confirmed_tool_cycle"] for item in tel))
            self.assertEqual(tel[1]["nudge_kind"], "tool_cycle")
            self.assertEqual(tel[period + 1]["nudge_kind"], "tool_cycle")
            self.assertEqual(tel[-1]["termination_reason"], "tool_cycle_loop")

    def test_cycle_resets(self):
        pair = [("lookup_chip", {"queries": [chip]}) for chip in ("74HC00", "74HC04")]
        self.worker(pair * 2 + [("lookup_chip", {"queries": ["74HC74"]})] + pair * 2 + [("patch_netlist", {"title": "New"})])
        tel = self.sess["round_telemetry"]
        self.assertEqual([tel[idx]["tool_cycle_streak"] for idx in (3, 4, 8, 9)], [1, 0, 1, 0])

    def test_empty_stalled_cooldown(self):
        stalled = [("patch_netlist", {"connect": [{"net": "Y", "nodes": [f"Missing{idx}.Q"]}]}) for idx in range(8)]
        productive = [("patch_netlist", {"title": f"Change {idx}", "auto_sim": False}) for idx in range(4)]
        self.worker(productive + stalled, empty=True)
        tel = self.sess["round_telemetry"]
        nudges = [idx for idx, item in enumerate(tel) if item["nudge_kind"] == "empty_stalled"]
        borrows = [idx for idx, item in enumerate(tel) if item.get("empty_think_deep_borrow")]
        # 4 blind EMPTY writes alone do NOT fire (rounds 0..4 stay clean), then 1st stalled error completes streak=3
        # and R29 fires synchronized factual nudge + 2-round api_effort="high" wake-up window (board cap 6): [5,6,8,9,11,12]
        self.assertEqual(nudges, [5, 8, 11])
        self.assertEqual(borrows, [5, 6, 8, 9, 11, 12])
        for bi in borrows:
            self.assertEqual(tel[bi]["api_effort"], "high")


class TestRound20ProbesAndSeqModules(unittest.TestCase):
    def setUp(self):
        self.session = app._new_session_fields()

    def tool(self, name, **args):
        return app._execute_tool(name, args, self.session)[0]

    def build(self, **args):
        result = self.tool("build_seq_module", auto_sim=False, **args)
        self.assertTrue(result.get("applied"), str(result)[:500])
        self.assertEqual(result["mutation"]["status"], "COMMITTED")
        return result

    def stage(self, cid="U1", chip="74HC161", modulus=16, **args):
        result = self.build(kind="counter_stage", id=cid, chip=chip, modulus=modulus, **args)
        self.assertTrue(result["self_verified"])
        self.assertEqual(result["self_verification"]["states_checked"], 16)
        self.assertEqual(result["self_verification"]["period"], modulus)
        return result

    def test_aligned_trace_sampling(self):
        self.stage()
        draft = self.session["draft_netlist"]
        for vectors in (None, [{"CLK": level} for level in (0, 1, 1, 0, 1)]):
            result = simulator.simulate_netlist(draft, cycles=5, reset_cycles=2, vectors=vectors, vector_layout="run_only")
            traces = result["net_traces"]
            self.assertEqual(set(traces), set(simulator._CompiledNetlist(draft).net_nodes))
            self.assertEqual(result["reg_pin_map"]["U1"]["RCO"], "<UNCONNECTED>")
            self.assertTrue(all(len(wave) == 7 and set(wave) <= set("01XZ") for wave in traces.values()))
            for idx, row in enumerate(result["states"]):
                self.assertEqual(traces["CLK"][idx], str(row["inputs"]["CLK"]))
                self.assertEqual("".join(traces[f"U1_Q{bit}"][idx] for bit in reversed(range(4))), row["regs"]["U1"])
            self.assertEqual(traces["U1_Q0"], "0001110" if vectors else "0001010")
        draft["inputs"][0]["kind"] = "signal"
        result = simulator.simulate_netlist(draft, mode="seq", cycles=3, reset_cycles=0)
        self.assertEqual(result["net_traces"]["U1_Q0"], "000")

    def test_window_probes_cache_and_projection(self):
        self.stage(carry_out={"net": "C"})
        self.stage("U2", enable_in={"net": "C"})
        self.tool("patch_netlist", auto_sim=False, add_components=[{"id": "U5A", "chip": "74HC04", "unit": "A"}],
                  connect=[{"net": "C", "nodes": ["U5A.A"]}, {"net": "MIN_CARRY_N", "nodes": ["U5A.Y"]}],
                  add_outputs=[{"name": "OUT", "net": "C"}])
        query = {"probe_signals": ["U1.RCO", "MIN_CARRY_N", "U1", "U5A.Y", "unknown", "min_carry_n"],
                 "sim_slice": {"offset": 14, "limit": 4}, "probe_run_only": True}
        self.assertFalse(self.tool("get_netlist_state", **query)["signal_probes"]["ok"])
        assertion = {"type": "output_sequence", "output": "OUT", "expected": "0" * 18, "contains": False}
        result = self.tool("simulate_netlist", cycles=18, reset_cycles=2, assertions=[assertion])
        self.assertEqual(result["validation_status"], "SPEC_FAIL")
        window = result["first_failure_pin_window"]
        self.assertEqual((window["fail_run_tick"], window["fail_cycle"], window["window_cycles"]), (15, 17, [15, 16, 17, 18]))
        self.assertEqual(window["pin_nets"]["U2"]["ENP"], "C")
        pins = window["ticks"][2]["reg_pins"]["U1"]
        self.assertEqual([pins[key] for key in ("CLK", "LD_N", "ENP", "RCO")], list("0111"))
        raw = self.session["last_sim"]
        self.assertEqual(simulator.build_first_failure_pin_window(raw, {"counterexample": {"tick": 15}}), window)
        self.assertIsNone(simulator.build_first_failure_pin_window(raw, {"type": "period"}))
        for obj in (result, app._snapshot_session(self.session, mutate_seq=False)):
            for field in ("net_traces", "reg_pin_map"):
                self.assertNotIn(field, json.dumps(obj))
        probes = self.tool("get_netlist_state", **query)["signal_probes"]
        self.assertEqual(probes["cycles"], [16, 19])
        self.assertEqual(probes["unresolved"], ["unknown"])
        self.assertEqual(probes["signals"]["U1.RCO"], {"net": "C", "waveform": "0100", "toggles": 2})
        for key in ("U5A.Y", "MIN_CARRY_N", "min_carry_n"):
            self.assertEqual(probes["signals"][key]["waveform"], "1011")
        self.assertEqual(probes["signals"]["U1.CLK"]["waveform"], "0000")
        key = app._canonical_tool_replay_key("get_netlist_state", query, self.session)
        self.assertNotEqual(key, app._canonical_tool_replay_key("get_netlist_state", {"probe_signals": ["C"]}, self.session))
        self.tool("simulate_netlist", cycles=18, reset_cycles=2, assertions=[assertion])
        self.assertNotEqual(key, app._canonical_tool_replay_key("get_netlist_state", query, self.session))
        self.session["last_sim_meta"]["netlist_key"] = "stale"
        self.assertFalse(self.tool("get_netlist_state", **query)["signal_probes"]["ok"])

    def test_carry_clock_warnings(self):
        for chip, pin in (("74HC161", "RCO"), ("74HC191", "RCO_N"), ("74HC191", "MAX_MIN")):
            self.session = app._new_session_fields()
            self.stage(chip=chip)
            self.tool("patch_netlist", connect=[{"net": "NEXT", "nodes": [f"U1.{pin}"]}], auto_sim=False)
            self.stage("U2", chip, enable_in={"net": "NEXT"})
            draft = self.session["draft_netlist"]
            self.assertNotIn("CARRY_DRIVES_CLOCK", str(simulator.check_erc(draft)["diagnostics"]))
            changed, _ = app._apply_netlist_patch(draft, {"move_pins": [{"pin": "U2.CLK", "to": "NEXT"}]})
            erc = simulator.check_erc(changed)
            self.assertTrue(erc["ok"], erc["errors"])
            self.assertIn("CARRY_DRIVES_CLOCK", str(erc["diagnostics"]))

    def test_synchronous_cascades_all_initial_states(self):
        for chip in ("74HC161", "74HC191"):
            self.session = app._new_session_fields()
            down = chip == "74HC191"
            self.stage("U1", chip, 10, carry_out={"net": "NEXT", "active_level": int(not down)})
            self.stage("U2", chip, 6, enable_in={"net": "NEXT"}, direction="down" if down else "up")
            draft = self.session["draft_netlist"]
            result = simulator.simulate_netlist(draft, cycles=62, reset_cycles=0, check_self_start=True)
            self.assertEqual(result["cycle_info"]["period"], 60)
            self.assertFalse(result["self_start"]["trapped_states"])
            for tick, row in enumerate(result["states"]):
                upper = -(tick // 10) if down else tick // 10
                self.assertEqual(row["regs"], {"U1": f"{tick % 10:04b}", "U2": f"{upper % 6:04b}"})
            if not down:
                self.assertEqual(result["net_traces"]["U2_LD_N"][50:60], "1" * 9 + "0")
            compiled = simulator._CompiledNetlist(draft)
            main = set(result["cycle_info"]["main_cycle"])
            for value in range(256):
                machine = simulator._Simulator(compiled)
                machine.set_state_tuple((value & 15, value >> 4))
                machine.step_clock({"CLK": 0}, ["CLK"])
                self.assertIn("".join(machine.get_state_bits_map().values()), main)

    def test_modes_reset_and_polarities(self):
        for chip, mode, low, high, direction in (("74HC161", "sync_load", 2, 8, "up"),
                                                ("74HC161", "async_clear", 0, 8, "up"),
                                                ("74HC191", "async_load", 1, 15, "up"),
                                                ("74HC191", "auto", 0, 15, "down")):
            self.session = app._new_session_fields()
            self.session["draft_netlist"] = {"inputs": [{"name": "E"}, {"name": "R"}]}
            result = self.stage(chip=chip, modulus=high-low+1, start_value=low, end_value=high, reset_mode=mode,
                                direction=direction, ext_reset={"net": "R", "active_level": 1},
                                enable_in={"net": "E", "active_level": int(chip == "74HC191")}, carry_out={"net": "C"})
            self.assertTrue(all(result["self_verification"][key] for key in ("hold_checked", "reset_checked", "carry_checked")))

    def test_display_sequence_and_svg(self):
        self.stage(modulus=12, q_nets=["L", "M", "N", "H_TENS"])
        self.build(kind="display_driver", decoder_id="U4", display_id="D1", bcd_nets=[f"U1.Q{bit}" for bit in range(4)])
        self.build(kind="display_driver", decoder_id="U5", display_id="D2", bcd_nets=["H_TENS"])
        compiled = simulator._CompiledNetlist(self.session["draft_netlist"])
        for pin in "BCD":
            self.assertEqual(compiled.get_pin_net("U5", pin), "GND")
        self.assertIsNone(compiled.get_pin_net("U4", "BI_RBO_N"))
        expected = [f"{digit}{digit >> 3}" for digit in range(10)] + ["[10]1", "[11]1"]
        result = self.tool("simulate_netlist", cycles=14, check_self_start=True, assertions=[
            {"type": "display_sequence", "expected": expected, "allow_non_decimal": True}])
        self.assertEqual(result.get("validation_status"), "SPEC_PASS", str(result.get("spec_check"))[:400])
        result, artifact, _ = app._execute_tool("render_schematic", {}, self.session)
        self.assertTrue(result["ok"], str(result)[:350])
        self.assertTrue(ET.fromstring(artifact["svg"]).tag.endswith("svg"))

    def test_transaction_previews_and_failures(self):
        args = dict(kind="counter_stage", id="U1", chip="74HC161", modulus=10)
        before = repr(self.session)
        preview = self.tool("build_seq_module", **args, apply=False)
        self.assertTrue(preview["transaction_acceptable"] and preview["would_apply"] and preview["self_verified"])
        self.assertFalse(preview["progress"])
        self.assertEqual(before, repr(self.session))
        for extra, code in (({"base_rev": 3}, "STALE_REVISION"), ({"direction": "down"}, "UNSUPPORTED_DIRECTION"),
                            ({"clk_net": "missing"}, "INVALID_PARAM"), ({"modulus": True}, "INVALID_PARAM"),
                            ({"apply": 1}, "INVALID_PARAM_TYPE"), ({"reset_mode": "async_load"}, "INVALID_PARAM")):
            self.assertEqual(self.tool("build_seq_module", **(args | extra))["code"], code)
        with patch.object(simulator, "simulate_netlist", return_value={"ok": False}):
            self.assertEqual(self.tool("build_seq_module", **(args | {"modulus": 16}))["code"], "SEQ_SELF_VERIFY_FAILED")
        self.assertEqual(before, repr(self.session))
        # Empty-draft display_driver with VCC/GND power rails must succeed cleanly
        s_disp = app._new_session_fields()
        disp_res = app._execute_tool(
            "build_seq_module",
            {"kind": "display_driver", "decoder_id": "U4", "display_id": "D1", "bcd_nets": ["VCC", "GND"], "auto_sim": False},
            s_disp,
        )[0]
        self.assertTrue(disp_res.get("applied") and disp_res.get("erc_ok"), disp_res)
        # validate="sim" preserves counter_stage metadata (q_nets, self_verification, self_verified)
        s_sim = app._new_session_fields()
        sim_res = app._execute_tool(
            "build_seq_module",
            {"kind": "counter_stage", "id": "U1", "chip": "74HC161", "modulus": 10, "validate": "sim"},
            s_sim,
        )[0]
        self.assertTrue(sim_res.get("applied") and sim_res.get("self_verified"), sim_res)
        self.assertEqual(sim_res.get("q_nets"), ["U1_Q0", "U1_Q1", "U1_Q2", "U1_Q3"])
        self.stage()
        self.session["inventory_overrides"] = {"74HC161": 1}
        before = repr(self.session)
        self.assertEqual(self.tool("build_seq_module", **args)["code"], "COMPONENT_EXISTS")
        self.assertEqual(self.tool("build_seq_module", **(args | {"id": "U2"}))["code"], "INVENTORY_EXCEEDED")
        self.assertEqual(before, repr(self.session))

    def test_reclaim_and_package_reuse(self):
        self.tool("patch_netlist", auto_sim=False, add_inputs=[{"name": "E"}],
                  add_components=[{"id": "U8A", "chip": "74HC04", "unit": "A"},
                                  {"id": "U8B", "chip": "74HC04", "unit": "B"}],
                  add_outputs=[{"name": "LIVE", "net": "LIVE"}],
                  connect=[{"net": "E", "nodes": ["E", "U8A.A", "U8B.A"]},
                           {"net": "LIVE", "nodes": ["U8A.Y"]}, {"net": "DEAD", "nodes": ["U8B.Y"]}])
        result = self.stage(modulus=10, reclaim_dead_gates=True)
        self.assertIn("U8B", result["reclaimed_dead_gates"])
        self.assertTrue(any(item["id"].startswith("U8") for item in result["added_components"]))


class TestRound21ObligationsInventoryAndFsmGuards(unittest.TestCase):
    def setUp(self):
        sid = "ut_r21_" + uuid.uuid4().hex[:10]
        self.sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)

    def test_p0_1_local_bom_not_global_inventory_override(self):
        # Local subcircuit BOM phrases MUST NOT trigger global inventory overrides!
        for msg in (
            "请按规范设计：① 74HC00 RS消抖；② 74HC74 4分频；③ 2×74HC74+74HC20 4路右移流水灯",
            "③ 2×74HC74+74HC20，加限流电阻",
            "用 2 片 74HC74 实现 4 路流水灯，用 1 片 74HC20 做反馈",
            "方案：74HC191×2 级联计数",
        ):
            ex = app._extract_session_inventory_from_message(msg)
            self.assertFalse(ex["matched"], f"False positive override for {msg!r}: {ex}")
        # All built-in LAB_TEMPLATES MUST produce zero false inventory overrides
        for tpl in prompts.LAB_TEMPLATES:
            joined = f"{tpl.get('title', '')} {tpl.get('summary', '')} {tpl.get('convention', '')} {tpl.get('prompt', '')}"
            ex_t = app._extract_session_inventory_from_message(joined)
            self.assertFalse(ex_t["matched"], f"Template {tpl.get('id')} false positive: {ex_t}")
        # Explicit stock declarations & semicolon continuation MUST work!
        ex_ok1 = app._extract_session_inventory_from_message("我手头只有 2×74HC74 和 1 片 74HC20")
        self.assertTrue(ex_ok1["matched"])
        self.assertEqual(ex_ok1["overrides"].get("74HC74"), 2)
        self.assertEqual(ex_ok1["overrides"].get("74HC20"), 1)
        ex_ok2 = app._extract_session_inventory_from_message("本次库存 74HC191×4，74HC48 最多 4 片")
        self.assertTrue(ex_ok2["matched"])
        self.assertEqual(ex_ok2["overrides"].get("74HC191"), 4)
        self.assertEqual(ex_ok2["overrides"].get("74HC48"), 4)
        ex_ok3 = app._extract_session_inventory_from_message("库存：4片74HC191；3片74HC74")
        self.assertTrue(ex_ok3["matched"])
        self.assertEqual(ex_ok3["overrides"].get("74HC191"), 4)
        self.assertEqual(ex_ok3["overrides"].get("74HC74"), 3)
        ex_ok4 = app._extract_session_inventory_from_message("4片74HC191，不够的话改用74HC161")
        self.assertTrue(ex_ok4["matched"])
        self.assertEqual(ex_ok4["overrides"].get("74HC191"), 4)
        ex_ok5 = app._extract_session_inventory_from_message("默认芯片每类限2片")
        self.assertTrue(ex_ok5["matched"])
        self.assertTrue(ex_ok5["has_default_ic"])
        self.assertEqual(ex_ok5["default_ic_limit"], 2)

    def test_p0_2_output_sequence_horizon_and_stimulus_coverage_warning(self):
        # Build controllable 8-bit sequence generator (broken I2=X first, then fixed I2=NOT_X)
        p_bad = {
            "add_components": [
                {"id": "U1", "chip": "74HC161"},
                {"id": "U2", "chip": "74HC151"},
                {"id": "U3A", "chip": "74HC04", "unit": "A"},
            ],
            "add_inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "X", "kind": "signal", "default": 0}],
            "add_outputs": [{"name": "Y", "net": "Y"}],
            "connect_bus": [{"from": "U1.Q[0:2]", "to": ["U2.S0", "U2.S1", "U2.S2"]}, {"from": "CLK", "to": ["U1.CLK"]}],
            "connect": [
                {"net": "X", "nodes": ["X", "U3A.A", "U2.I0", "U2.I4", "U2.I2"]},
                {"net": "NOT_X", "nodes": ["U3A.Y", "U2.I7"]},
                {"net": "VCC", "nodes": ["U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT", "U2.I1", "U2.I6"]},
                {"net": "GND", "nodes": ["U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.E_N", "U2.I3", "U2.I5"]},
                {"net": "Y", "nodes": ["U2.Y"]},
            ],
            "auto_sim": False,
        }
        r0, _, _ = app._execute_tool("patch_netlist", p_bad, self.sess)
        self.assertTrue(r0["erc_ok"], r0)
        a1 = {"type": "output_sequence", "output": "Y", "expected": "01100011", "when_inputs": {"X": 0}, "contains": False}
        a2 = {"type": "output_sequence", "output": "Y", "expected": "11001010", "when_inputs": {"X": 1}, "contains": False}
        # Fail BOTH branches in a 16-cycle combined run -> locks 2 obligations with min_cycles=16
        r_fail, _, _ = app._execute_tool(
            "simulate_netlist",
            {"cycles": 16, "reset_cycles": 1, "vectors": [{"X": 0}] * 8 + [{"X": 1}] * 8, "assertions": [a1, a2]},
            self.sess,
        )
        self.assertFalse(r_fail["ok"])
        self.assertEqual(len(self.sess["session_failed_obligations"]), 2)
        # Fix U2.I2 -> NOT_X
        r_fix, _, _ = app._execute_tool("patch_netlist", {"move_pins": [{"pin": "U2.I2", "from": "X", "to": "NOT_X"}], "auto_sim": False}, self.sess)
        self.assertTrue(r_fix["erc_ok"])
        # Running 8 cycles with 16 vectors and BOTH assertions triggers INSUFFICIENT_STIMULUS_COVERAGE
        # while STILL immediately retiring A1 (length 8 satisfied)!
        r_cov, _, _ = app._execute_tool(
            "simulate_netlist",
            {"cycles": 8, "reset_cycles": 1, "vector_layout": "run_only",
             "vectors": [{"X": 0}] * 8 + [{"X": 1}] * 8, "assertions": [a1, a2]},
            self.sess,
        )
        self.assertFalse(r_cov["ok"])
        self.assertIn("stimulus_coverage_warning", r_cov)
        self.assertEqual(r_cov["stimulus_coverage_warning"]["code"], "INSUFFICIENT_STIMULUS_COVERAGE")
        self.assertEqual(r_cov["stimulus_coverage_warning"]["suggested_min_run_cycles"], 16)
        self.assertEqual(r_cov["stimulus_coverage_warning"]["unused_vector_count"], 8)
        # A1 MUST already be retired after its 8-tick PASS (leaving only A2!)
        self.assertEqual(len(self.sess["session_failed_obligations"]), 1)
        self.assertEqual(self.sess["session_failed_obligations"][0]["assertion"]["expected"], "11001010")
        # Now verify A2 alone in 8 cycles -> retires A2 and achieves SPEC_PASS!
        r_pass2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"cycles": 8, "reset_cycles": 1, "vector_layout": "run_only",
             "vectors": [{"X": 1}] * 8, "assertions": [a2]},
            self.sess,
        )
        self.assertTrue(r_pass2["ok"], r_pass2)
        self.assertEqual(r_pass2["validation_status"], "SPEC_PASS")
        self.assertEqual(self.sess["session_failed_obligations"], [])
        # Anti-cheat check 1: non-output_sequence obligations STILL enforce full min_cycles!
        ob_period = {"type": "period", "min_cycles": 20, "first_failure_tick": 18, "assertion": {"type": "period", "expected": 16}}
        self.assertEqual(app._obligation_required_cycles(ob_period), 20)
        # Anti-cheat check 2 (Astra P1-01): late unexpected X/Z output_sequence failure CANNOT be retired by shortening!
        ob_unk = {
            "type": "output_sequence", "min_cycles": 6, "first_failure_tick": 5, "failure_kind": "unexpected_unknown",
            "assertion": {"type": "output_sequence", "output": "Y", "expected": "01", "offset": 1, "when_inputs": {"X": 0}},
        }
        self.assertEqual(app._obligation_required_cycles(ob_unk), 6)
        # Compatible when_inputs (Astra P2-02) MUST NOT overestimate min_cycles (8, not 16!)
        sim_comp = {
            "mode": "sequential", "unused_vector_count": 0, "sequences": {"Z": "01010101"},
            "states": [{"phase": "run", "cycle": i, "inputs": {"X": 0, "Y": 0}, "outputs": {"Z": i % 2}} for i in range(8)],
        }
        aa_comp = [
            {"type": "output_sequence", "output": "Z", "expected": "01010101", "when_inputs": {"X": 0}},
            {"type": "output_sequence", "output": "Z", "expected": "01010101", "when_inputs": {"X": 0, "Y": 1}},
        ]
        sc_comp = app._import_logic_verifier().evaluate_spec_assertions(sim_comp, aa_comp)
        self.assertIsNone(app._build_stimulus_coverage_warning(sim_comp, sc_comp, aa_comp, 8))

    def test_p0_3_intra_patch_conflict_vs_committed_conflict(self):
        app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U3A", "chip": "74HC74", "unit": "A"},
                    {"id": "U3B", "chip": "74HC74", "unit": "B"},
                ],
                "auto_sim": False,
            },
            self.sess,
        )
        # Intra-patch self-conflict (U3A.D assigned in both connect and connect_bus, NOT in committed draft)
        r_intra, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "connect": [{"net": "D1", "nodes": ["U3A.D"]}],
                "connect_bus": [{"from": "U3B.Q", "to": ["U3A.D"], "net_prefix": "Q3"}],
                "validate": "erc",
            },
            self.sess,
        )
        self.assertFalse(r_intra["ok"])
        self.assertEqual(r_intra["code"], "PIN_CONFLICT_IN_PATCH")
        self.assertIn("切勿使用 move_pins", r_intra["error"])
        # Committed draft conflict still returns PIN_ALREADY_OWNED with move_pins guidance
        app._execute_tool("patch_netlist", {"connect": [{"net": "D1", "nodes": ["U3A.D"]}], "auto_sim": False}, self.sess)
        r_comm, _, _ = app._execute_tool(
            "patch_netlist",
            {"connect": [{"net": "D2", "nodes": ["U3A.D"]}], "validate": "erc"},
            self.sess,
        )
        self.assertFalse(r_comm["ok"])
        self.assertEqual(r_comm["code"], "PIN_ALREADY_OWNED")
        self.assertIn("move_pins", r_comm["error"])
        # Astra P2-01: remove_nets + recreate same net name + conflicting net -> PIN_CONFLICT_IN_PATCH!
        r_recreate, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "remove_nets": ["D1"],
                "connect": [{"net": "D1", "nodes": ["U3A.D"]}, {"net": "D2", "nodes": ["U3A.D"]}],
                "validate": "erc",
            },
            self.sess,
        )
        self.assertFalse(r_recreate["ok"])
        self.assertEqual(r_recreate["code"], "PIN_CONFLICT_IN_PATCH")
        # Astra P2-04: net name containing code substring MUST NOT spoof structured error code!
        r_spoof, _, _ = app._execute_tool(
            "patch_netlist",
            {"connect": [{"net": "PIN_ALREADY_OWNED_NET", "nodes": ["NO_SUCH_COMP.A"]}], "validate": "erc"},
            self.sess,
        )
        self.assertFalse(r_spoof["ok"])
        self.assertEqual(r_spoof["code"], "INVALID_PIN")

    def test_p0_4_fsm_dedup_truth_cache_and_pre_draft_stall(self):
        base_fsm = {
            "mode": "fsm_check",
            "initial_state": "0111",
            "state_bits": 4,
            "transitions": {"0111": "1011", "1011": "1101", "1101": "1110", "1110": "0111"},
            "state_domain": [f"{i:04b}" for i in range(16)],
        }
        # Extra annotation keys and reordered state_domain MUST map to identical readonly_sig,
        # while duplicate state_domain entries MUST NEVER alias a valid proof (Astra P1-02)!
        k1 = app._canonical_tool_replay_key("verify_logic", base_fsm, self.sess)[-1]
        k2 = app._canonical_tool_replay_key(
            "verify_logic",
            {**base_fsm, "state_bits_note": "extra note", "state_domain": list(reversed(base_fsm["state_domain"]))},
            self.sess,
        )[-1]
        k_dup = app._canonical_tool_replay_key(
            "verify_logic",
            {**base_fsm, "state_domain": list(base_fsm["state_domain"]) + ["0000"]},
            self.sess,
        )[-1]
        self.assertEqual(k1, k2)
        self.assertNotEqual(k1, k_dup)
        # Execute verify_logic(fsm_check) -> verdict & compaction truth cache MUST preserve UNPROVEN!
        res_vl, _, meta_vl = app._execute_tool("verify_logic", base_fsm, self.sess)
        self.assertEqual(res_vl["physical_self_starting"], "UNPROVEN")
        self.assertIn("UNPROVEN", meta_vl["summary"])
        verdict = app._compact_verify_logic_verdict(res_vl)
        self.assertIn("physical_self_starting=UNPROVEN", verdict)
        self.assertIn("missing_states=12", verdict)
        cache_txt = app._format_logic_derivation_cache(self.sess)
        self.assertIn("physical_self_starting=UNPROVEN", cache_txt)
        self.assertIn("尚缺 12 个未覆盖物理态", cache_txt)
        # Non-periodic pre-draft duplicate reads (A, B, C then A, C, B, A, B) defeat period-2/3 cycle check
        # and MUST trigger pre_draft_phase nudge then pause via pre_draft_stalled (tool_replay_loop)!
        tt_args = {"mode": "truth_table", "inputs": ["Q0", "Q1"], "expressions": {"Y": "Q0 & Q1"}}
        sim_args = {"mode": "simplify", "inputs": ["A", "B"], "expr": "A & B | A & ~B"}
        response = TestRound12RuntimeControls._make_sse_response
        calls = [base_fsm, tt_args, sim_args, base_fsm, sim_args, tt_args, base_fsm, tt_args]
        replies = [
            response(
                reasoning=f"Analyze step {idx}.",
                reasoning_tokens=40,
                tool_calls=[{"index": 0, "id": f"v{idx}", "function": {"name": "verify_logic", "arguments": json.dumps(a)}}],
            )
            for idx, a in enumerate(calls)
        ]
        replies.append(response(content="Done.", reasoning="End.", reasoning_tokens=20))
        run, _ = TestRound12RuntimeControls._run_worker(self, sess=self.sess, user_message="设计电路", replies=replies)
        self.assertEqual(run["terminal_event"]["payload"].get("stop_reason"), "tool_replay_loop")
        nudges = [item.get("nudge_kind") for item in self.sess["round_telemetry"]]
        self.assertIn("pre_draft_phase", nudges)
        self.assertEqual(len(self.sess["round_telemetry"]), 8)


class TestRound22PeriodDiagnosticsAndBatchPinConflicts(unittest.TestCase):
    def setUp(self):
        self.sid = "ut_r22_" + uuid.uuid4().hex[:10]
        self.sess = app._get_session(self.sid)
        self.addCleanup(app._delete_session, self.sid)
        self.lab6_nl = TestRound18SimulatorTimingAndLoopGuards._make_lab6_mux_seq_gen()

    def test_step2_period_conditional_hint_anti_bypass_and_fact_card_provenance(self):
        # Case A: Prompt WITHOUT required_output_sequences (e.g. genuine mod-8 counter task)
        # -> period=8 FAIL MUST NOT suggest rewriting to 16, and dummy output_sequence + period=16 MUST be blocked!
        r_no_req, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": self.lab6_nl,
                "cycles": 16,
                "reset_cycles": 0,
                "assertions": [{"type": "period", "expected": 8}],
            },
            self.sess,
        )
        self.assertFalse(r_no_req["ok"])
        pd_no_req = r_no_req.get("period_diagnostic") or {}
        self.assertFalse(pd_no_req.get("output_sequences_all_verified"))
        self.assertIn("内部主循环周期", pd_no_req.get("message", ""))
        self.assertNotIn("改写为", pd_no_req.get("message", ""))
        # Anti-bypass: inventing an unrequested output_sequence + period=16 CANNOT clear period=8!
        r_bypass, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 16,
                "reset_cycles": 0,
                "vectors": [{"x": 0}] * 16,
                "assertions": [
                    {"type": "output_sequence", "output": "Y", "expected": "01100011", "contains": False},
                    {"type": "period", "expected": 16},
                ],
            },
            self.sess,
        )
        self.assertFalse(r_bypass["ok"], "Unrequested output_sequence must NOT clear period=8 via period=16!")
        self.assertEqual([o["type"] for o in self.sess["session_failed_obligations"]], ["period"])

        # Case B: Prompt WITH explicit required_output_sequences
        sid_b = "ut_r22b_" + uuid.uuid4().hex[:10]
        sess_b = app._get_session(sid_b)
        self.addCleanup(app._delete_session, sid_b)
        sess_b["task_requirements"] = {
            "requires_output_sequence": True,
            "required_output_sequences": ["01100011", "11001010"],
        }
        # Only 1 of 2 sequences passed -> STILL must NOT suggest rewriting to 16
        r_partial, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": self.lab6_nl,
                "cycles": 16,
                "reset_cycles": 0,
                "vectors": [{"x": 0}] * 16,
                "assertions": [
                    {"type": "output_sequence", "output": "Y", "expected": "01100011", "when_inputs": {"x": 0}},
                    {"type": "period", "expected": 8},
                ],
            },
            sess_b,
        )
        self.assertFalse(r_partial["ok"])
        self.assertFalse((r_partial.get("period_diagnostic") or {}).get("output_sequences_all_verified"))
        self.assertNotIn("改写为", (r_partial.get("period_diagnostic") or {}).get("message", ""))

        # Second sequence passes -> NOW ALL required output sequences are verified -> conditional hint recommends period=16!
        r_all_seq, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 16,
                "reset_cycles": 0,
                "vectors": [{"x": 1}] * 16,
                "assertions": [
                    {"type": "output_sequence", "output": "Y", "expected": "11001010", "when_inputs": {"x": 1}},
                    {"type": "period", "expected": 8},
                ],
            },
            sess_b,
        )
        self.assertFalse(r_all_seq["ok"])
        pd_ready = r_all_seq.get("period_diagnostic") or {}
        self.assertTrue(pd_ready.get("output_sequences_all_verified"))
        self.assertIn("16", pd_ready.get("message", ""))
        self.assertIn("改写为", pd_ready.get("message", ""))

        # Rewriting period=8 -> period=16 clears obligation AND leaves provenance on fact card + persisted session!
        r_clear, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 16,
                "reset_cycles": 0,
                "vectors": [{"x": 1}] * 16,
                "assertions": [{"type": "period", "expected": 16}],
            },
            sess_b,
        )
        self.assertTrue(r_clear["ok"], r_clear)
        self.assertEqual(sess_b["session_failed_obligations"], [])
        self.assertTrue(sess_b["period_rewrites"])
        fact_card = app._build_deterministic_delivery_fact_card(sess_b)
        self.assertIn("周期断言由 8 改为 16，内部周期 16，输出序列已验证", fact_card)
        # Persist & reload preserves period_rewrites
        sess_b["messages"].append({"role": "user", "content": "test"})
        app._persist_session_snapshot(sid_b, app._snapshot_session(sess_b))
        reloaded = app._load_session_from_disk(sid_b)
        self.assertEqual(reloaded["period_rewrites"], sess_b["period_rewrites"])

    def test_step3_batch_pin_conflicts_fanout_and_output_port_merge_example(self):
        # Lab-5-like single patch with 4 simultaneous intra-patch conflicts (output fanout + passive + input)
        r_batch, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1A", "chip": "74HC00", "unit": "A"},
                    {"id": "U3A", "chip": "74HC74", "unit": "A"},
                    {"id": "U3B", "chip": "74HC74", "unit": "B"},
                    {"id": "R1", "chip": "RES", "value": "10k"},
                    {"id": "LED0", "chip": "LED"},
                ],
                "set_inputs": [{"name": "SW", "kind": "signal", "default": 0}],
                "add_outputs": [
                    {"name": "LED0", "net": "LED0"},
                    {"name": "Q_OUT", "net": "Q"},
                ],
                "connect": [
                    {"net": "VCC", "nodes": ["U1A.A", "R1.P2"]},
                    {"net": "SW", "nodes": ["R1.P2"]},
                    {"net": "RS_R", "nodes": ["U1A.A"]},
                    {"net": "RS_S", "nodes": ["U1A.Y"]},
                    {"net": "Q", "nodes": ["U1A.Y", "U3A.CLK"]},
                    {"net": "Q3", "nodes": ["U3A.Q"]},
                    {"net": "D2", "nodes": ["U3A.Q", "U3B.D"]},
                    {"net": "LED0", "nodes": ["U3A.Q", "LED0.A"]},
                ],
                "validate": "erc",
            },
            self.sess,
        )
        self.assertFalse(r_batch["ok"])
        self.assertFalse(r_batch["applied"])
        self.assertEqual(r_batch["code"], "PIN_CONFLICT_IN_PATCH")
        # Must NOT auto-merge or mutate draft!
        self.assertEqual(self.sess["netlist_rev"], 0)
        self.assertIsNone(self.sess.get("draft_netlist"))
        # Must list ALL 4 conflicts in ONE shot!
        self.assertEqual(r_batch["conflict_count"], 4)
        pins_reported = {c["pin"] for c in r_batch["pin_conflicts"]}
        self.assertEqual(pins_reported, {"R1.P2", "U1A.A", "U1A.Y", "U3A.Q"})
        # Restored fanout guidance + no move_pins + concrete merge example WITH outputs.net update!
        self.assertIn("一个推挽输出可直接扇出到多个输入负载", r_batch["error"])
        self.assertIn("切勿使用 move_pins", r_batch["error"])
        u3a_c = next(c for c in r_batch["pin_conflicts"] if c["pin"] == "U3A.Q")
        self.assertEqual(u3a_c["existing_net"], "Q3")
        self.assertEqual(u3a_c["attempted_nets"], ["D2", "LED0"])
        self.assertEqual(u3a_c["output_port_updates"], [{"name": "LED0", "old_net": "LED0", "net": "Q3"}])
        self.assertEqual(
            u3a_c["merge_example"]["connect"],
            [{"net": "Q3", "nodes": ["U3A.Q", "U3B.D", "LED0.A"]}],
        )
        self.assertEqual(
            u3a_c["merge_example"]["add_outputs"],
            [{"name": "LED0", "net": "Q3"}],
        )
        self.assertNotIn("outputs", u3a_c["merge_example"])
        self.assertIn("add_outputs", r_batch["error"])

        # Committed draft conflict (output + input) MUST report BOTH under PIN_ALREADY_OWNED!
        r_seed, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U3A", "chip": "74HC74", "unit": "A"},
                    {"id": "U3B", "chip": "74HC74", "unit": "B"},
                    {"id": "LED0", "chip": "LED"},
                ],
                "connect": [
                    {"net": "Q3", "nodes": ["U3A.Q"]},
                    {"net": "D_OLD", "nodes": ["U3B.D"]},
                ],
                "auto_sim": False,
            },
            self.sess,
        )
        self.assertTrue(r_seed["ok"], r_seed)
        r_comm_batch, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_outputs": [{"name": "LED0_PORT", "net": "LED0_NET"}],
                "connect": [
                    {"net": "LED0_NET", "nodes": ["U3A.Q", "LED0.A"]},
                    {"net": "D_NEW", "nodes": ["U3B.D"]},
                ],
                "validate": "erc",
            },
            self.sess,
        )
        self.assertFalse(r_comm_batch["ok"])
        self.assertEqual(r_comm_batch["code"], "PIN_ALREADY_OWNED")
        self.assertEqual(r_comm_batch["conflict_count"], 2)
        self.assertIn("move_pins", r_comm_batch["error"])
        self.assertIn("LED0_PORT", r_comm_batch["error"])
        self.assertEqual(self.sess["netlist_rev"], 1)

    def test_astra_r22_p1_01_mod_counter_cannot_bypass_via_unsolicited_display(self):
        # P1-01: Task "设计模5计数器" has display_required=False -> unsolicited SEG7 display MUST NOT clear period=5!
        app._sync_task_checklist(self.sess, "用 74HC161 设计一个模5计数器")
        self.assertFalse(self.sess["task_requirements"]["display_required"])
        self.assertFalse(self.sess["task_requirements"]["requires_seg7"])
        nl_mod10 = TestRound11ObservablesAcceptanceAndSpeed._make_mod10_with_seg7()
        r1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_mod10, "cycles": 14, "assertions": [{"type": "period", "expected": 5}]},
            self.sess,
        )
        self.assertFalse(r1["ok"])
        r2, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 14,
                "assertions": [
                    {"type": "period", "expected": 10},
                    {"type": "display_sequence", "counter_spec": {"fields": [{"min": 0, "max": 9, "width": 1}]}},
                ],
            },
            self.sess,
        )
        self.assertFalse(r2["ok"], "Unsolicited SEG7 display must NOT bypass period=5 on a non-display counter task!")
        self.assertEqual([o["type"] for o in self.sess["session_failed_obligations"]], ["period"])

    def test_astra_r22_p1_02_03_p2_07_builtin_templates_semantic_requirements(self):
        expected = {
            "exp1": (True, True, False, []),
            "exp2": (True, False, False, []),
            "exp3": (False, False, False, []),
            "exp4": (True, False, False, []),
            "exp5": (True, False, False, []),
            "exp6": (False, False, False, ["01100011", "11001010"]),
            "exp7": (True, True, False, []),
            "exp8": (True, True, True, []),
            "exp9": (True, False, False, []),
        }
        for tpl in prompts.LAB_TEMPLATES:
            tid = tpl["id"]
            if tid not in expected:
                continue
            prompt_txt = f"请按「{tpl['name']}」的规范设计电路并完成仿真与出图：\n{tpl['summary']}"
            sid_t = f"ut_tpl_{tid}_{uuid.uuid4().hex[:6]}"
            st = app._get_session(sid_t)
            self.addCleanup(app._delete_session, sid_t)
            app._sync_task_checklist(st, prompt_txt)
            req = st["task_requirements"]
            exp_disp, exp_seg7, exp_ss, exp_seqs = expected[tid]
            self.assertEqual(req["display_required"], exp_disp, f"{tid} display_required mismatch: {req}")
            self.assertEqual(req["requires_seg7"], exp_seg7, f"{tid} requires_seg7 mismatch: {req}")
            self.assertEqual(req["requires_self_start"], exp_ss, f"{tid} requires_self_start mismatch: {req}")
            self.assertEqual(req["required_output_sequences"], exp_seqs, f"{tid} required_output_sequences mismatch: {req}")

    def test_astra_r22_p2_01_02_cross_rev_provenance_and_replay_invalidation(self):
        self.sess["task_requirements"] = {
            "requires_output_sequence": True,
            "required_output_sequences": ["01100011", "11001010"],
        }
        import copy as _copy
        nl_a = _copy.deepcopy(self.lab6_nl)
        nl_b = _copy.deepcopy(self.lab6_nl)
        nl_b["outputs"] = [{"name": "Y_ALT", "net": "Y"}]
        # Fail period=8 on A
        r_a1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_a, "cycles": 16, "reset_cycles": 0, "assertions": [{"type": "period", "expected": 8}]},
            self.sess,
        )
        self.assertFalse(r_a1["ok"])
        # Replay key for period=16 BEFORE vs AFTER sequence verification MUST differ (P2-02)
        p16_args = {"cycles": 16, "reset_cycles": 0, "assertions": [{"type": "period", "expected": 16}]}
        rk_before = app._canonical_tool_replay_key("simulate_netlist", p16_args, self.sess)[-1]
        # Pass both sequences and period=16 on B (clears session_obligations, leaves failed_asserts_map[A])
        r_b, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_b,
                "cycles": 16,
                "reset_cycles": 0,
                "vectors": [{"x": 0}] * 8 + [{"x": 1}] * 8,
                "assertions": [
                    {"type": "output_sequence", "output": "Y_ALT", "expected": "01100011", "when_inputs": {"x": 0}},
                    {"type": "output_sequence", "output": "Y_ALT", "expected": "11001010", "when_inputs": {"x": 1}},
                    {"type": "period", "expected": 16},
                ],
            },
            self.sess,
        )
        self.assertTrue(r_b["ok"], r_b)
        # Restore A, pass both sequences -> replay key for period=16 MUST invalidate, and clearing A MUST record provenance on A!
        r_a_seq, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_a,
                "cycles": 16,
                "reset_cycles": 0,
                "vectors": [{"x": 0}] * 8 + [{"x": 1}] * 8,
                "assertions": [
                    {"type": "output_sequence", "output": "Y", "expected": "01100011", "when_inputs": {"x": 0}},
                    {"type": "output_sequence", "output": "Y", "expected": "11001010", "when_inputs": {"x": 1}},
                ],
            },
            self.sess,
        )
        self.assertFalse(r_a_seq["ok"])  # still blocked by prior failed period=8 on A
        rk_after = app._canonical_tool_replay_key("simulate_netlist", p16_args, self.sess)[-1]
        self.assertNotEqual(rk_before, rk_after)
        r_a_p16, _, _ = app._execute_tool("simulate_netlist", p16_args, self.sess)
        self.assertTrue(r_a_p16["ok"], r_a_p16)
        fc_a = app._build_deterministic_delivery_fact_card(self.sess)
        self.assertIn("周期断言由 8 改为 16，内部周期 16，输出序列已验证", fc_a)

    def test_astra_r22_p2_03_04_05_06_m01_02_patch_conflict_edge_cases(self):
        # P2-03: Conflicting output + second totem output MUST still raise DRIVER_CONFLICT!
        r_drv, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U3A", "chip": "74HC74", "unit": "A"},
                    {"id": "U3B", "chip": "74HC74", "unit": "B"},
                ],
                "connect": [
                    {"net": "A", "nodes": ["U3A.Q"]},
                    {"net": "B", "nodes": ["U3A.Q", "U3B.Q"]},
                ],
                "validate": "erc",
            },
            self.sess,
        )
        self.assertFalse(r_drv["ok"])
        self.assertEqual(r_drv["code"], "DRIVER_CONFLICT")

        # P2-04: External input SW on conflicting net MUST suppress merge_example (never suggest shorting U3A.Q to SW!)
        r_ext, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [{"id": "U3A", "chip": "74HC74", "unit": "A"}],
                "set_inputs": [{"name": "SW", "kind": "signal", "default": 0}],
                "connect": [
                    {"net": "A", "nodes": ["U3A.Q"]},
                    {"net": "B", "nodes": ["U3A.Q", "SW"]},
                ],
                "validate": "erc",
            },
            self.sess,
        )
        self.assertFalse(r_ext["ok"])
        self.assertEqual(r_ext["code"], "PIN_CONFLICT_IN_PATCH")
        self.assertNotIn("merge_example", r_ext["pin_conflicts"][0])
        self.assertIn("外部输入 SW", r_ext["error"])

        # P2-05 + M-01: Loads added in separate connect items for B MUST all appear in merge_example; exact-case port matching!
        r_split, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U3A", "chip": "74HC74", "unit": "A"},
                    {"id": "U3B", "chip": "74HC74", "unit": "B"},
                ],
                "set_outputs": [
                    {"name": "OUT_LOWER", "net": "b"},
                    {"name": "OUT_UPPER", "net": "B"},
                ],
                "connect": [
                    {"net": "A", "nodes": ["U3A.Q"]},
                    {"net": "B", "nodes": ["U3B.D"]},
                    {"net": "B", "nodes": ["U3A.Q"]},
                    {"net": "B", "nodes": ["U3A.D"]},
                ],
                "validate": "erc",
            },
            self.sess,
        )
        self.assertFalse(r_split["ok"])
        self.assertEqual(r_split["code"], "PIN_CONFLICT_IN_PATCH")
        c0 = r_split["pin_conflicts"][0]
        self.assertEqual(set(c0["merge_example"]["connect"][0]["nodes"]), {"U3A.Q", "U3B.D", "U3A.D"})
        self.assertEqual(c0["output_port_updates"], [{"name": "OUT_UPPER", "old_net": "B", "net": "A"}])

        # P2-06: set_nets duplicates MUST go through batch ownership collection (PIN_CONFLICT_IN_PATCH)
        r_sn, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [{"id": "U3A", "chip": "74HC74", "unit": "A"}],
                "set_nets": [
                    {"name": "A", "nodes": ["U3A.Q"]},
                    {"name": "B", "nodes": ["U3A.Q"]},
                ],
                "validate": "erc",
            },
            self.sess,
        )
        self.assertFalse(r_sn["ok"])
        self.assertEqual(r_sn["code"], "PIN_CONFLICT_IN_PATCH")
        self.assertEqual(r_sn["conflict_count"], 1)

        # M-02: Mixed-origin patch (1 patch conflict + 1 committed conflict) uses mixed header without contradicting itself
        app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U3A", "chip": "74HC74", "unit": "A"},
                    {"id": "U3B", "chip": "74HC74", "unit": "B"},
                ],
                "connect": [{"net": "COMMIT_D", "nodes": ["U3B.D"]}],
                "auto_sim": False,
            },
            self.sess,
        )
        r_mix, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "connect": [
                    {"net": "P1", "nodes": ["U3A.D"]},
                    {"net": "P2", "nodes": ["U3A.D"]},
                    {"net": "NEW_D", "nodes": ["U3B.D"]},
                ],
                "validate": "erc",
            },
            self.sess,
        )
        self.assertFalse(r_mix["ok"])
        self.assertEqual(r_mix["conflict_count"], 2)
        self.assertIn("混合引脚冲突", r_mix["error"])
        self.assertIn("[同补丁自冲突]", r_mix["error"])
        self.assertIn("[已提交草稿占用]", r_mix["error"])

    def test_claude_task1_add_outputs_apply_mixed_driver_and_reset_off_by_one(self):
        # 1.1: Applying merge_example verbatim (connect + add_outputs) MUST update the output port net!
        r_conf, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U3A", "chip": "74HC74", "unit": "A"},
                    {"id": "U3B", "chip": "74HC74", "unit": "B"},
                    {"id": "LED0", "chip": "LED"},
                ],
                "add_outputs": [{"name": "LED0", "net": "LED0"}],
                "connect": [
                    {"net": "Q3", "nodes": ["U3A.Q"]},
                    {"net": "LED0", "nodes": ["U3A.Q", "LED0.A"]},
                    {"net": "D2", "nodes": ["U3A.Q", "U3B.D"]},
                ],
                "validate": "erc",
            },
            self.sess,
        )
        self.assertFalse(r_conf["ok"])
        me = r_conf["pin_conflicts"][0]["merge_example"]
        self.assertIn("add_outputs", me)
        # Re-submit following merge_example verbatim
        r_apply, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U3A", "chip": "74HC74", "unit": "A"},
                    {"id": "U3B", "chip": "74HC74", "unit": "B"},
                    {"id": "LED0", "chip": "LED"},
                ],
                "add_outputs": me["add_outputs"],
                "connect": me["connect"],
                "auto_sim": False,
            },
            self.sess,
        )
        self.assertTrue(r_apply["ok"], r_apply)
        self.assertEqual(self.sess["draft_netlist"]["outputs"], [{"name": "LED0", "net": "Q3"}])

        # 1.2: Mixed DRIVER_CONFLICT + unrelated PIN_CONFLICT_IN_PATCH MUST return BOTH together!
        sid_m = "ut_t1_mix_" + uuid.uuid4().hex[:8]
        sess_m = app._get_session(sid_m)
        self.addCleanup(app._delete_session, sid_m)
        r_both, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1A", "chip": "74HC00", "unit": "A"},
                    {"id": "U1B", "chip": "74HC00", "unit": "B"},
                    {"id": "U3A", "chip": "74HC74", "unit": "A"},
                ],
                "connect": [
                    {"net": "SHORT", "nodes": ["U1A.Y", "U1B.Y"]},
                    {"net": "N1", "nodes": ["U3A.D"]},
                    {"net": "N2", "nodes": ["U3A.D"]},
                ],
                "validate": "erc",
            },
            sess_m,
        )
        self.assertFalse(r_both["ok"])
        self.assertEqual(r_both["code"], "DRIVER_CONFLICT")
        self.assertTrue(r_both.get("hard_conflicts"))
        self.assertEqual(r_both.get("conflict_count"), 1)
        self.assertEqual(r_both["pin_conflicts"][0]["pin"], "U3A.D")
        self.assertIn("DRIVER_CONFLICT", r_both["error"])
        self.assertIn("U3A.D", r_both["error"])

        # 1.3: reset_cycles=1 consuming 1st x=0 vector (leaving 7/8 samples) -> explicit off-by-one reason!
        sid_s = "ut_t1_samp_" + uuid.uuid4().hex[:8]
        sess_s = app._get_session(sid_s)
        self.addCleanup(app._delete_session, sid_s)
        r_off1, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": self.lab6_nl,
                "cycles": 16,
                "reset_cycles": 1,
                "vector_layout": "reset_and_run",
                "vectors": [{"x": 0}] * 8 + [{"x": 1}] * 8,
                "assertions": [
                    {"type": "output_sequence", "output": "Y", "expected": "01100011", "when_inputs": {"x": 0}},
                    {"type": "output_sequence", "output": "Y", "expected": "11001010", "when_inputs": {"x": 1}},
                ],
            },
            sess_s,
        )
        self.assertFalse(r_off1["ok"])
        a1_res = r_off1["spec_check"]["results"][0]
        self.assertEqual(a1_res["status"], "INCONCLUSIVE")
        self.assertIn("前 1 个向量用于复位", a1_res["reason"])
        self.assertIn("还差 1 拍", a1_res["reason"])
        cov_w = r_off1.get("stimulus_coverage_warning") or {}
        self.assertIn("前 1 个向量用于复位", cov_w.get("message", ""))
        self.assertIn("还差 1 拍", cov_w.get("message", ""))

    def test_claude_task2_general_requirements_fact_card_and_subcircuit_provenance(self):
        # 2.1: General requirement extraction on multi-part prompt (no lab hardcoding)
        exp5_tpl = next(t for t in prompts.LAB_TEMPLATES if t["id"] == "exp5")
        exp5_prompt = f"请按「{exp5_tpl['name']}」的规范设计电路并完成仿真与出图：\n{exp5_tpl['summary']}"
        app._sync_task_checklist(self.sess, exp5_prompt)
        ext = self.sess["task_requirements"].get("extracted_requirements") or []
        kinds = {r["kind"] for r in ext}
        for need in ("debounce", "freq_div", "counter_dir", "lamp_count", "lamp_pattern", "shift_dir"):
            self.assertIn(need, kinds, f"Missing {need} in {ext}")
        # Must NOT pollute extracted_requirements with UI wrapper prefix!
        self.assertFalse(any("请按" in r.get("label", "") for r in ext), ext)

        # 2.2: Fact card splits verified vs unverified and NEVER claims full pass when unverified items remain
        # Simulate a partial circuit (Lab 6 netlist with only output_sequence verified) under exp5 requirements
        r_sim, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": self.lab6_nl,
                "cycles": 16,
                "reset_cycles": 0,
                "assertions": [{"type": "period", "expected": 16}],
            },
            self.sess,
        )
        self.assertTrue(r_sim["ok"], r_sim)
        fc = app._build_deterministic_delivery_fact_card(self.sess)
        self.assertIn("未验证的题目要求", fc)
        self.assertIn("4 分频（未验证）", fc)
        self.assertIn("加法计数方向（未验证）", fc)
        self.assertIn("消抖动开关", fc)
        self.assertIn("不代表完全达标", fc)
        # Render MUST still be allowed (soft warning, no new deadlock!)
        r_ren, _, _ = app._execute_tool("render_schematic", {}, self.sess)
        self.assertTrue(r_ren["ok"], r_ren)

        # 2.3: simulate_subcircuit failure -> later PASS with changed expectation leaves non-blocking provenance on fact card!
        r_sub_fail, _, _ = app._execute_tool(
            "simulate_subcircuit",
            {
                "scope": ["U1"],
                "cycles": 16,
                "reset_cycles": 0,
                "assertions": [{"type": "period", "expected": 8}],
            },
            self.sess,
        )
        self.assertFalse(r_sub_fail["ok"])
        # Must NOT create hard session_failed_obligations!
        self.assertEqual(self.sess["session_failed_obligations"], [])
        r_sub_pass, _, _ = app._execute_tool(
            "simulate_subcircuit",
            {
                "scope": ["U1"],
                "cycles": 16,
                "reset_cycles": 0,
                "assertions": [{"type": "period", "expected": 16}],
            },
            self.sess,
        )
        self.assertTrue(r_sub_pass["ok"], r_sub_pass)
        self.assertTrue(self.sess["subcircuit_assertion_changes"])
        fc2 = app._build_deterministic_delivery_fact_card(self.sess)
        self.assertIn("子电路断言变更留痕", fc2)
        self.assertIn("period=8 → period=16", fc2)

    def test_claude_task3_undriven_rs_latch_not_oscillation_and_real_oscillators_rejected(self):
        # 3.1: RS latch with BOTH external inputs wired -> accepted!
        r_ok, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1A", "chip": "74HC00", "unit": "A"},
                    {"id": "U1B", "chip": "74HC00", "unit": "B"},
                ],
                "set_inputs": [
                    {"name": "S_N", "kind": "signal", "default": 1},
                    {"name": "R_N", "kind": "signal", "default": 1},
                ],
                "set_outputs": [{"name": "Q", "net": "Q"}],
                "connect": [
                    {"net": "S_N", "nodes": ["S_N", "U1A.A"]},
                    {"net": "R_N", "nodes": ["R_N", "U1B.A"]},
                    {"net": "Q", "nodes": ["U1A.Y", "U1B.B"]},
                    {"net": "Q_N", "nodes": ["U1B.Y", "U1A.B"]},
                ],
                "auto_sim": False,
            },
            self.sess,
        )
        self.assertTrue(r_ok["ok"], r_ok)

        # 3.2: RS latch with BOTH external inputs missing port nodes -> treated as incomplete/missing driver, NO "振荡"!
        sid_u = "ut_t3_undrv_" + uuid.uuid4().hex[:8]
        sess_u = app._get_session(sid_u)
        self.addCleanup(app._delete_session, sid_u)
        r_undrv, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1A", "chip": "74HC00", "unit": "A"},
                    {"id": "U1B", "chip": "74HC00", "unit": "B"},
                ],
                "set_inputs": [
                    {"name": "S_N", "kind": "signal", "default": 1},
                    {"name": "R_N", "kind": "signal", "default": 1},
                ],
                "connect": [
                    {"net": "S_N", "nodes": ["U1A.A"]},
                    {"net": "R_N", "nodes": ["U1B.A"]},
                    {"net": "Q", "nodes": ["U1A.Y", "U1B.B"]},
                    {"net": "Q_N", "nodes": ["U1B.Y", "U1A.B"]},
                ],
                "validate": "erc",
            },
            sess_u,
        )
        self.assertTrue(r_undrv["ok"], r_undrv)
        self.assertEqual(r_undrv.get("draft_status"), "incomplete")
        joined_u = json.dumps(r_undrv, ensure_ascii=False)
        self.assertNotIn("振荡", joined_u)
        self.assertIn("缺少驱动", joined_u)
        self.assertIn('{"net":"S_N","nodes":["S_N"]}', r_undrv["erc"]["warnings"][0])

        # 3.3: Single-gate self-feedback, odd inverter ring, and gated ring oscillator MUST STILL be rejected!
        for case_name, patch_args in [
            (
                "single_gate_self_fb",
                {
                    "add_components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
                    "connect": [{"net": "LOOP", "nodes": ["U1A.Y", "U1A.A"]}],
                },
            ),
            (
                "odd_inverter_ring",
                {
                    "add_components": [
                        {"id": "U1A", "chip": "74HC04", "unit": "A"},
                        {"id": "U1B", "chip": "74HC04", "unit": "B"},
                        {"id": "U1C", "chip": "74HC04", "unit": "C"},
                    ],
                    "connect": [
                        {"net": "N1", "nodes": ["U1A.Y", "U1B.A"]},
                        {"net": "N2", "nodes": ["U1B.Y", "U1C.A"]},
                        {"net": "N3", "nodes": ["U1C.Y", "U1A.A"]},
                    ],
                },
            ),
            (
                "gated_ring_oscillator",
                {
                    "add_components": [
                        {"id": "U1A", "chip": "74HC00", "unit": "A"},
                        {"id": "U2A", "chip": "74HC04", "unit": "A"},
                        {"id": "U2B", "chip": "74HC04", "unit": "B"},
                    ],
                    "set_inputs": [{"name": "EN", "kind": "signal", "default": 0}],
                    "connect": [
                        {"net": "EN", "nodes": ["EN", "U1A.A"]},
                        {"net": "N1", "nodes": ["U1A.Y", "U2A.A"]},
                        {"net": "N2", "nodes": ["U2A.Y", "U2B.A"]},
                        {"net": "N3", "nodes": ["U2B.Y", "U1A.B"]},
                    ],
                },
            ),
        ]:
            sid_o = f"ut_t3_{case_name}_{uuid.uuid4().hex[:6]}"
            sess_o = app._get_session(sid_o)
            self.addCleanup(app._delete_session, sid_o)
            r_osc, _, _ = app._execute_tool("patch_netlist", {**patch_args, "validate": "erc"}, sess_o)
            self.assertFalse(r_osc["ok"], f"{case_name} must still be rejected: {r_osc}")
            self.assertEqual(r_osc.get("code"), "COMB_FEEDBACK_OSCILLATION", case_name)

    def test_claude_task4_controlled_model_assertion_correction_and_guards(self):
        # 4.1: Replay Q=SW -> Q=~SW on an inverter (model-authored polarity mistake) -> ALLOWED, fact card records it, circuit unchanged!
        inv_nl = {
            "title": "DebounceInv",
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "inputs": [{"name": "SW", "kind": "signal", "default": 0}],
            "outputs": [{"name": "Q", "net": "Q"}],
            "nets": [
                {"name": "SW", "nodes": ["SW", "U1A.A"]},
                {"name": "Q", "nodes": ["U1A.Y"]},
            ],
        }
        app._sync_task_checklist(self.sess, "构成消抖动开关并验证输出")
        r_wrong, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": inv_nl, "mode": "comb", "assertions": [{"type": "truth_table_expr", "output": "Q", "expr": "SW"}]},
            self.sess,
        )
        self.assertFalse(r_wrong["ok"])
        self.assertEqual(self.sess["session_failed_obligations"][0].get("source"), "model")
        # Dropping assertion ONLY -> still BLOCKED!
        r_drop, _, _ = app._execute_tool("simulate_netlist", {"mode": "comb"}, self.sess)
        self.assertFalse(r_drop["ok"])
        # Collapsing Q=SW to constant Q=1 (weakening) MUST be rejected by _find_valid_model_correction!
        self.assertIsNone(
            app._find_valid_model_correction(
                self.sess["session_failed_obligations"][0],
                [{"type": "truth_table_expr", "output": "Q", "expr": "1"}],
                sess=self.sess,
                elec_fp=app._canonical_netlist_fp(inv_nl),
                spec_check=None,
            )
        )
        # Correcting Q=SW -> Q=~SW (same target, same variable coverage, passes!) -> ALLOWED!
        r_fix, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "comb", "assertions": [{"type": "truth_table_expr", "output": "Q", "expr": "~SW"}]},
            self.sess,
        )
        self.assertTrue(r_fix["ok"], r_fix)
        self.assertEqual(self.sess["netlist_rev"], 1)
        self.assertEqual(self.sess["session_failed_obligations"], [])
        fc_fix = app._build_deterministic_delivery_fact_card(self.sess)
        self.assertIn("模型更正过断言：`Q=SW` → `Q=~SW`，请人工核对", fc_fix)
        # 2nd correction on the SAME (elec_fp, target) MUST be BLOCKED!
        r_wrong2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "comb", "assertions": [{"type": "truth_table_expr", "output": "Q", "expr": "SW"}]},
            self.sess,
        )
        self.assertFalse(r_wrong2["ok"])
        r_fix2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "comb", "assertions": [{"type": "truth_table_expr", "output": "Q", "expr": "~SW"}]},
            self.sess,
        )
        self.assertFalse(r_fix2["ok"], "Second correction on same circuit & target MUST be blocked!")

        # 4.2: Lab 6 target sequences CANNOT be corrected or shortened!
        sid_l6 = "ut_t4_l6_" + uuid.uuid4().hex[:6]
        sess_l6 = app._get_session(sid_l6)
        self.addCleanup(app._delete_session, sid_l6)
        exp6_tpl = next(t for t in prompts.LAB_TEMPLATES if t["id"] == "exp6")
        app._sync_task_checklist(sess_l6, exp6_tpl["summary"])
        r_l6_bad, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": self.lab6_nl,
                "cycles": 16,
                "reset_cycles": 0,
                "vectors": [{"x": 0}] * 16,
                "assertions": [{"type": "output_sequence", "output": "Y", "expected": "11001010", "when_inputs": {"x": 0}}],
            },
            sess_l6,
        )
        self.assertFalse(r_l6_bad["ok"])
        self.assertEqual(sess_l6["session_failed_obligations"][0]["source"], "requirement")
        r_l6_swap, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 16,
                "reset_cycles": 0,
                "vectors": [{"x": 0}] * 16,
                "assertions": [{"type": "output_sequence", "output": "Y", "expected": "01100011", "when_inputs": {"x": 0}}],
            },
            sess_l6,
        )
        self.assertFalse(r_l6_swap["ok"], "Requirement-sourced output_sequence MUST NOT be corrected!")

        # 4.3: Model-sourced output_sequence CANNOT be shortened from 8 bits to 4 bits!
        sid_sh = "ut_t4_sh_" + uuid.uuid4().hex[:6]
        sess_sh = app._get_session(sid_sh)
        self.addCleanup(app._delete_session, sid_sh)
        app._sync_task_checklist(sess_sh, "测试自由计数输出")
        r_sh1, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": self.lab6_nl,
                "cycles": 16,
                "reset_cycles": 0,
                "vectors": [{"x": 0}] * 16,
                "assertions": [{"type": "output_sequence", "output": "Y", "expected": "11111111", "contains": False}],
            },
            sess_sh,
        )
        self.assertFalse(r_sh1["ok"])
        self.assertEqual(sess_sh["session_failed_obligations"][0]["source"], "model")
        r_sh2, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "cycles": 16,
                "reset_cycles": 0,
                "vectors": [{"x": 0}] * 16,
                "assertions": [{"type": "output_sequence", "output": "Y", "expected": "0110", "contains": False}],
            },
            sess_sh,
        )
        self.assertFalse(r_sh2["ok"], "Shortening 8-bit model sequence to 4-bit MUST be blocked!")

        # 4.4: Mod-8 counter task running at period 16 MUST NOT clear via model correction!
        sid_m8 = "ut_t4_m8_" + uuid.uuid4().hex[:6]
        sess_m8 = app._get_session(sid_m8)
        self.addCleanup(app._delete_session, sid_m8)
        app._sync_task_checklist(sess_m8, "用 74HC161 设计一个模8计数器")
        r_m8_1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": self.lab6_nl, "cycles": 16, "reset_cycles": 0, "assertions": [{"type": "period", "expected": 8}]},
            sess_m8,
        )
        self.assertFalse(r_m8_1["ok"])
        self.assertEqual(sess_m8["session_failed_obligations"][0]["source"], "requirement")
        r_m8_2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"cycles": 16, "reset_cycles": 0, "assertions": [{"type": "period", "expected": 16}]},
            sess_m8,
        )
        self.assertFalse(r_m8_2["ok"], "Mod-8 counter task MUST NOT bypass period=8 via model correction!")

        # 4.5: Lab 5 requirements (div-4 / up-counter / 4-lamp 3-on-1-off right-shift) MUST be classified as requirement
        # strictly within their own subtask scopes (R27: no cross-subtask leakage into sub_1)!
        sid_l5 = "ut_t4_l5_" + uuid.uuid4().hex[:6]
        sess_l5 = app._get_session(sid_l5)
        self.addCleanup(app._delete_session, sid_l5)
        exp5_tpl = next(t for t in prompts.LAB_TEMPLATES if t["id"] == "exp5")
        app._sync_task_checklist(sess_l5, exp5_tpl["summary"])
        # sub_1 is RS debounce only -> period/counter assertions belong to sub_2, NOT leaked into sub_1
        self.assertEqual(app._classify_assertion_source({"type": "period", "expected": 4}, sess_l5, scope_id="sub_1"), "model")
        for a_chk, sc_id in (
            ({"type": "period", "expected": 4}, "sub_2"),
            ({"type": "output_sequence", "output": "Q1", "expected": "0011"}, "sub_2"),
            ({"type": "state_sequence", "expected": ["00", "01", "10", "11"]}, "sub_3"),
            ({"type": "reg_range", "reg": "U1", "min": 0, "max": 3}, "sub_2"),
        ):
            self.assertEqual(app._classify_assertion_source(a_chk, sess_l5, scope_id=sc_id), "requirement", (a_chk, sc_id))

        # 4.6: Legacy obligation without 'source' field defaults to 'requirement' -> blocked!
        self.assertIsNone(
            app._find_valid_model_correction(
                {"type": "truth_table_expr", "assertion": {"type": "truth_table_expr", "output": "Q", "expr": "SW"}},
                [{"type": "truth_table_expr", "output": "Q", "expr": "~SW"}],
                sess=self.sess,
                elec_fp="dummy",
                spec_check=None,
            )
        )


class TestRound23AstraAuditHardening(unittest.TestCase):
    """Negative regression tests closing all 2 P0, 7 P1, 6 P2, and 2 Minor Astra R23 findings."""

    def setUp(self) -> None:
        self.sid = "ut_r23_" + uuid.uuid4().hex[:8]
        self.sess = app._get_session(self.sid)
        self.addCleanup(app._delete_session, self.sid)
        self.inv_nl = {
            "title": "InvR23",
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "inputs": [{"name": "SW", "kind": "signal", "default": 0}],
            "outputs": [{"name": "Q", "net": "Q"}],
            "nets": [
                {"name": "SW", "nodes": ["SW", "U1A.A"]},
                {"name": "Q", "nodes": ["U1A.Y"]},
            ],
        }
        self.lab6_nl = {
            "title": "Lab6R23",
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2", "chip": "74HC151", "unit": "A"},
                {"id": "U3A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock"},
                {"name": "x", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "x", "nodes": ["x", "U3A.A", "U2.I0", "U2.I4"]},
                {"name": "x_n", "nodes": ["U3A.Y", "U2.I2", "U2.I6", "U2.I7"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT", "U2.I1"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.E_N", "U2.I3", "U2.I5"]},
                {"name": "Q0", "nodes": ["U1.Q0", "U2.S0"]},
                {"name": "Q1", "nodes": ["U1.Q1", "U2.S1"]},
                {"name": "Q2", "nodes": ["U1.Q2", "U2.S2"]},
                {"name": "Y", "nodes": ["U2.Y"]},
            ],
        }

    def test_p0_01_formula_comb_and_later_clarification_classified_as_requirement(self):
        # Short boolean formula "设计 Q=SW" MUST be requirement -> blocks Q=SW -> Q=~SW
        app._sync_task_checklist(self.sess, "设计 Q=SW")
        a_sw = {"type": "truth_table_expr", "output": "Q", "expr": "SW"}
        self.assertEqual(app._classify_assertion_source(a_sw, self.sess), "requirement")
        r1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": self.inv_nl, "mode": "comb", "assertions": [a_sw]},
            self.sess,
        )
        self.assertFalse(r1["ok"])
        r2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "comb", "assertions": [{"type": "truth_table_expr", "output": "Q", "expr": "~SW"}]},
            self.sess,
        )
        self.assertFalse(r2["ok"], "Explicit '设计 Q=SW' requirement MUST NOT be rewritten to Q=~SW!")

        # Named combinational tasks (XOR / full-adder) -> requirement
        sid_xor = "ut_r23_xor_" + uuid.uuid4().hex[:6]
        sess_xor = app._get_session(sid_xor)
        self.addCleanup(app._delete_session, sid_xor)
        app._sync_task_checklist(sess_xor, "用与非门实现两输入异或门")
        self.assertEqual(
            app._classify_assertion_source({"type": "truth_table_expr", "output": "Y", "expr": "A ^ B"}, sess_xor),
            "requirement",
        )

        # Follow-up user clarification after initial request MUST also accumulate into full_requirement_text!
        sid_fu = "ut_r23_fu_" + uuid.uuid4().hex[:6]
        sess_fu = app._get_session(sid_fu)
        self.addCleanup(app._delete_session, sid_fu)
        app._sync_task_checklist(sess_fu, "请构成消抖动开关")
        self.assertEqual(app._classify_assertion_source(a_sw, sess_fu), "model")
        app._sync_task_checklist(sess_fu, "补充要求：必须满足 Q=SW")
        self.assertEqual(app._classify_assertion_source(a_sw, sess_fu), "requirement")

    def test_p0_02_semantic_tautology_and_dropped_effective_variable_rejected(self):
        app._sync_task_checklist(self.sess, "构成消抖动开关")
        ob_sw = {
            "type": "truth_table_expr",
            "source": "model",
            "assertion": {"type": "truth_table_expr", "output": "Q", "expr": "SW"},
        }
        # Tautology SW | ~SW (semantically constant 1!) MUST be rejected!
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_sw,
                [{"type": "truth_table_expr", "output": "Q", "expr": "SW | ~SW"}],
                sess=self.sess,
                elec_fp="fp1",
                spec_check=None,
            )
        )
        # Dropped effective variable A | (B & ~B) (mentions B syntactically, semantically only A!) MUST be rejected!
        ob_ab = {
            "type": "truth_table_expr",
            "source": "model",
            "assertion": {"type": "truth_table_expr", "output": "Q", "expr": "A & B"},
        }
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_ab,
                [{"type": "truth_table_expr", "output": "Q", "expr": "A | (B & ~B)"}],
                sess=self.sess,
                elec_fp="fp1",
                spec_check=None,
            )
        )
        # Valid polarity flip ~SW still passes semantic support check!
        cand_ok = {"type": "truth_table_expr", "output": "Q", "expr": "~SW"}
        self.assertIsNotNone(
            app._find_valid_model_correction(
                ob_sw,
                [cand_ok],
                sess=self.sess,
                elec_fp="fp1",
                spec_check=None,
            )
        )

    def test_p1_01_p1_02_when_inputs_rejection_and_untruncated_consumed_ledger(self):
        # P1-01: precheck rejects when_inputs on truth_table_expr, AND _assertion_target_key ignores it!
        lv = app._import_logic_verifier()
        pre = lv.precheck_spec_assertions(
            self.inv_nl,
            [{"type": "truth_table_expr", "output": "Q", "expr": "~SW", "when_inputs": {"tag": 1}}],
        )
        self.assertFalse(pre["ok"])
        self.assertTrue(any("when_inputs" in e.get("error", "") for e in pre["errors"]), pre)
        self.assertEqual(
            app._assertion_target_key({"type": "truth_table_expr", "output": "Q", "expr": "SW"}),
            app._assertion_target_key({"type": "truth_table_expr", "output": "Q", "expr": "~SW", "when_inputs": {"k": 1}}),
        )

        # P1-02: Even after >16 distinct corrections truncate model_assertion_corrections display list,
        # consumed_correction_keys MUST STILL block a 2nd correction on the 1st target!
        app._sync_task_checklist(self.sess, "构成消抖动开关")
        for idx in range(18):
            app._record_model_assertion_correction(
                self.sess,
                "fp_trunc",
                {"type": "truth_table_expr", "assertion": {"type": "truth_table_expr", "output": f"Q{idx}", "expr": "SW"}},
                {"type": "truth_table_expr", "output": f"Q{idx}", "expr": "~SW"},
            )
        self.assertEqual(len(self.sess["model_assertion_corrections"]), 16)
        self.assertEqual(len(self.sess["consumed_correction_keys"]), 18)
        ob_q0 = {
            "type": "truth_table_expr",
            "source": "model",
            "assertion": {"type": "truth_table_expr", "output": "Q0", "expr": "SW"},
        }
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_q0,
                [{"type": "truth_table_expr", "output": "Q0", "expr": "~SW"}],
                sess=self.sess,
                elec_fp="fp_trunc",
                spec_check=None,
            ),
            "Truncating 16-item display history MUST NOT reset one-shot correction budget for Q0!",
        )

    def test_p1_03_p2_01_non_weakening_guards_and_exact_result_binding(self):
        app._sync_task_checklist(self.sess, "测试辅助信号")
        # 1) truth_table_rows: dropping a row or dropping an output key -> rejected
        ob_rows = {
            "type": "truth_table_rows",
            "source": "model",
            "assertion": {
                "type": "truth_table_rows",
                "rows": [
                    {"inputs": {"A": 0}, "outputs": {"Y": 0, "Z": 1}},
                    {"inputs": {"A": 1}, "outputs": {"Y": 1, "Z": 0}},
                ],
            },
        }
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_rows,
                [{"type": "truth_table_rows", "rows": [{"inputs": {"A": 0}, "outputs": {"Y": 0, "Z": 1}}]}],
                sess=self.sess,
                elec_fp="fp",
                spec_check=None,
            )
        )
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_rows,
                [
                    {
                        "type": "truth_table_rows",
                        "rows": [
                            {"inputs": {"A": 0}, "outputs": {"Y": 1}},
                            {"inputs": {"A": 1}, "outputs": {"Y": 0}},
                        ],
                    }
                ],
                sess=self.sess,
                elec_fp="fp",
                spec_check=None,
            )
        )
        # 2) reg_range: [0,3] -> [0,0] collapse rejected
        ob_rr = {"type": "reg_range", "source": "model", "assertion": {"type": "reg_range", "reg": "U1", "min": 0, "max": 3}}
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_rr,
                [{"type": "reg_range", "reg": "U1", "min": 0, "max": 0}],
                sess=self.sess,
                elec_fp="fp",
                spec_check=None,
            )
        )
        # 3) state_sequence: omitted cycle defaults to True, so cycle=False is a weakening -> rejected
        ob_ss = {
            "type": "state_sequence",
            "source": "model",
            "assertion": {"type": "state_sequence", "reg": "U1", "expected": ["00", "01", "10", "11"]},
        }
        cand_ss_weak = {"type": "state_sequence", "reg": "U1", "expected": ["11", "10", "01", "00"], "cycle": False}
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_ss,
                [cand_ss_weak],
                sess=self.sess,
                elec_fp="fp",
                spec_check=None,
                passed_results_by_id={id(cand_ss_weak): {"status": "PASS", "observed": "11,10,01,00"}},
            )
        )
        # 4) output_sequence: new X/Z wildcard rejected; P2-01: truth_table_expr with orig_checked_rows>0 fails closed when result missing or shrunk
        ob_os = {
            "type": "output_sequence",
            "source": "model",
            "assertion": {"type": "output_sequence", "output": "Y", "expected": "0101"},
        }
        cand_xz = {"type": "output_sequence", "output": "Y", "expected": "XXXX"}
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_os,
                [cand_xz],
                sess=self.sess,
                elec_fp="fp",
                spec_check=None,
                passed_results_by_id={id(cand_xz): {"status": "PASS", "observed": "1010"}},
            )
        )
        ob_tte = {
            "type": "truth_table_expr",
            "source": "model",
            "orig_checked_rows": 4,
            "assertion": {"type": "truth_table_expr", "output": "Q", "expr": "SW"},
        }
        cand_tte = {"type": "truth_table_expr", "output": "Q", "expr": "~SW"}
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_tte,
                [cand_tte],
                sess=self.sess,
                elec_fp="fp",
                spec_check=None,
                passed_results_by_id=None,
            ),
            "P2-01: missing passed_results_by_id with orig_checked_rows>0 MUST fail closed!",
        )
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_tte,
                [cand_tte],
                sess=self.sess,
                elec_fp="fp",
                spec_check=None,
                passed_results_by_id={id(cand_tte): {"status": "PASS", "checked_rows": 2}},
            ),
            "P2-01: shrunk checked_rows (2 < 4) MUST fail closed!",
        )
        self.assertIsNotNone(
            app._find_valid_model_correction(
                ob_tte,
                [cand_tte],
                sess=self.sess,
                elec_fp="fp",
                spec_check=None,
                passed_results_by_id={id(cand_tte): {"status": "PASS", "checked_rows": 4}},
            )
        )
        # 5) cross_transition: altering expect_delta or loosening require_only_on_trigger rejected
        ob_ct = {
            "type": "cross_transition",
            "source": "model",
            "assertion": {"type": "cross_transition", "source": "U1", "target": "U2", "from": 9, "to": 0, "expect_delta": 1},
        }
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_ct,
                [{"type": "cross_transition", "source": "U1", "target": "U2", "from": 9, "to": 0, "expect_delta": 0}],
                sess=self.sess,
                elec_fp="fp",
                spec_check=None,
            )
        )
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_ct,
                [{"type": "cross_transition", "source": "U1", "target": "U2", "from": 9, "to": 0, "expect_delta": 1, "require_only_on_trigger": False}],
                sess=self.sess,
                elec_fp="fp",
                spec_check=None,
            )
        )

    def test_p1_04_05_07_p2_04_fact_card_strict_requirement_coverage(self):
        # Set up Lab 5 requirements
        exp5_tpl = next(t for t in prompts.LAB_TEMPLATES if t["id"] == "exp5")
        app._sync_task_checklist(self.sess, exp5_tpl["summary"])
        fp = app._canonical_netlist_fp(self.lab6_nl)
        self.sess["draft_netlist"] = copy.deepcopy(self.lab6_nl)
        self.sess["netlist_rev"] = 1
        self.sess["validated_rev"] = 1
        self.sess["spec_validated_rev"] = 1
        # Inject weak/bogus passing assertions that MUST NOT certify Lab 5 requirements:
        # - 4-bit "0001" (single cycle, not >=2 repeating periods for 4 分频)
        # - reg_range [0,3] (not exact modulus)
        # - state_sequence [0,2,0] (+2 step, not +1 up-counter)
        # - 4 identical "1110" strings (vertical 3-ones, NOT synchronized horizontal 3-on-1-off shift!)
        # - 3 constant "111" strings (no movement for right shift!)
        self.sess["verified_assertions_by_fp"][fp] = [
            {"assertion": {"type": "output_sequence", "output": "CLK_DIV", "expected": "0001"}, "result": {}, "run_epoch": 1},
            {"assertion": {"type": "reg_range", "reg": "U1", "min": 0, "max": 3}, "result": {}, "run_epoch": 1},
            {"assertion": {"type": "state_sequence", "reg": "U1", "expected": ["0", "2", "0"]}, "result": {}, "run_epoch": 1},
            {"assertion": {"type": "output_sequence", "output": "L0", "expected": "1110"}, "result": {}, "run_epoch": 2},
            {"assertion": {"type": "output_sequence", "output": "L1", "expected": "1110"}, "result": {}, "run_epoch": 2},
            {"assertion": {"type": "output_sequence", "output": "L2", "expected": "1110"}, "result": {}, "run_epoch": 2},
            {"assertion": {"type": "output_sequence", "output": "L3", "expected": "1110"}, "result": {}, "run_epoch": 2},
        ]
        ver, unver = app._evaluate_requirement_coverage(self.sess, self.lab6_nl, {})
        self.assertEqual(ver, [], f"Bogus weak assertions MUST NOT certify any Lab 5 requirement: ver={ver}")
        self.assertGreaterEqual(len(unver), 6, unver)

        # P1-07: Lab 6 swapped x=0 / x=1 evidence MUST NOT certify x=0=01100011!
        sid_l6 = "ut_r23_l6cov_" + uuid.uuid4().hex[:6]
        sess_l6 = app._get_session(sid_l6)
        self.addCleanup(app._delete_session, sid_l6)
        exp6_tpl = next(t for t in prompts.LAB_TEMPLATES if t["id"] == "exp6")
        app._sync_task_checklist(sess_l6, exp6_tpl["summary"])
        sess_l6["draft_netlist"] = copy.deepcopy(self.lab6_nl)
        sess_l6["netlist_rev"] = 1
        sess_l6["validated_rev"] = 1
        sess_l6["spec_validated_rev"] = 1
        sess_l6["verified_output_sequence_evidence"][fp] = [
            {"output": "Y", "expected": "01100011", "when_inputs": {"x": 1}},
            {"output": "Y", "expected": "11001010", "when_inputs": {"x": 0}},
        ]
        ver6, unver6 = app._evaluate_requirement_coverage(sess_l6, self.lab6_nl, {})
        self.assertEqual(ver6, [], f"Swapped x=0/x=1 evidence MUST NOT certify Lab 6 sequences: ver={ver6}")
        self.assertEqual(len(unver6), 2, unver6)

        # P2-06: Lab 9 "两个灯亮右移" MUST NOT extract lamp_count=2 (while "控制 8 路 LED" legitimately extracts lamp_count=8)!
        exp9_tpl = next(t for t in prompts.LAB_TEMPLATES if t["id"] == "exp9")
        ext9 = app._extract_general_requirements(exp9_tpl["summary"])
        lamp_cnts = [r["params"]["count"] for r in ext9 if r.get("kind") == "lamp_count"]
        self.assertNotIn(2, lamp_cnts, ext9)
        self.assertIn(8, lamp_cnts, ext9)

    def test_p1_06_floating_gated_ring_oscillator_and_self_fb_scc_still_rejected(self):
        # Floating EN on NAND(EN, Y3) -> INV -> INV STILL oscillates when EN=1 -> MUST be hard-rejected!
        r_ring, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1A", "chip": "74HC00", "unit": "A"},
                    {"id": "U2A", "chip": "74HC04", "unit": "A"},
                    {"id": "U2B", "chip": "74HC04", "unit": "B"},
                ],
                "connect": [
                    {"net": "EN_FLOAT", "nodes": ["U1A.A"]},
                    {"net": "N1", "nodes": ["U1A.Y", "U2A.A"]},
                    {"net": "N2", "nodes": ["U2A.Y", "U2B.A"]},
                    {"net": "N3", "nodes": ["U2B.Y", "U1A.B"]},
                ],
                "validate": "erc",
            },
            self.sess,
        )
        self.assertFalse(r_ring["ok"], r_ring)
        self.assertEqual(r_ring.get("code"), "COMB_FEEDBACK_OSCILLATION")

        # Multi-net SCC containing a direct self-feedback inverter + floating pin MUST STILL be rejected!
        sid_sf = "ut_r23_sf_" + uuid.uuid4().hex[:6]
        sess_sf = app._get_session(sid_sf)
        self.addCleanup(app._delete_session, sid_sf)
        r_sf, _, _ = app._execute_tool(
            "patch_netlist",
            {
                "add_components": [
                    {"id": "U1A", "chip": "74HC00", "unit": "A"},
                    {"id": "U1B", "chip": "74HC00", "unit": "B"},
                ],
                "connect": [
                    {"net": "FLOAT_X", "nodes": ["U1A.A"]},
                    {"net": "Q", "nodes": ["U1A.Y", "U1A.B", "U1B.A"]},
                    {"net": "Q2", "nodes": ["U1B.Y", "U1B.B"]},
                ],
                "validate": "erc",
            },
            sess_sf,
        )
        self.assertFalse(r_sf["ok"], r_sf)
        self.assertEqual(r_sf.get("code"), "COMB_FEEDBACK_OSCILLATION")

    def test_p2_02_03_05_m01_m02_drift_subcircuit_fp_move_tie_and_reset_consumed(self):
        # P2-03 & M-02: Same assertion failing on broken circuit then passing on fixed circuit MUST NOT log false subcircuit change!
        self.sess["draft_netlist"] = copy.deepcopy(self.inv_nl)
        r_sf1, _, _ = app._execute_tool(
            "simulate_subcircuit",
            {"scope": ["U1A"], "mode": "comb", "assertions": [{"type": "truth_table_expr", "output": "Q", "expr": "SW"}]},
            self.sess,
        )
        self.assertFalse(r_sf1["ok"])
        buf_nl = copy.deepcopy(self.inv_nl)
        buf_nl["components"].append({"id": "U1B", "chip": "74HC04", "unit": "B"})
        buf_nl["nets"] = [
            {"name": "SW", "nodes": ["SW", "U1A.A"]},
            {"name": "MID", "nodes": ["U1A.Y", "U1B.A"]},
            {"name": "Q", "nodes": ["U1B.Y"]},
        ]
        self.sess["draft_netlist"] = buf_nl
        r_sf2, _, _ = app._execute_tool(
            "simulate_subcircuit",
            {"scope": ["U1A", "U1B"], "mode": "comb", "assertions": [{"type": "truth_table_expr", "output": "Q", "expr": "SW"}]},
            self.sess,
        )
        self.assertTrue(r_sf2["ok"], r_sf2)
        self.assertEqual(self.sess["subcircuit_assertion_changes"], [])

        # P2-05: tie_pins output-to-rail + move_pins pin conflict both surface cleanly
        sid_mt = "ut_r23_mt_" + uuid.uuid4().hex[:6]
        sess_mt = app._get_session(sid_mt)
        self.addCleanup(app._delete_session, sid_mt)
        app._execute_tool(
            "patch_netlist",
            {
                "add_components": [{"id": "U1A", "chip": "74HC00", "unit": "A"}],
                "connect": [{"net": "Y1", "nodes": ["U1A.Y"]}],
                "auto_sim": False,
            },
            sess_mt,
        )
        r_tie, _, _ = app._execute_tool(
            "patch_netlist",
            {"tie_pins": {"VCC": ["U1A.Y"]}, "validate": "erc"},
            sess_mt,
        )
        self.assertFalse(r_tie["ok"])
        self.assertEqual(r_tie.get("code"), "OUTPUT_RAIL_SHORT")
        self.assertEqual(r_tie.get("conflict_count"), 1)

        # M-01: reset_vectors_consumed clamps to len(vectors) when len(vectors) < reset_cycles
        sim_short = simulator.simulate_netlist(
            self.lab6_nl,
            mode="seq",
            cycles=8,
            reset_cycles=3,
            vectors=[{"x": 0}],
            vector_layout="reset_and_run",
        )
        self.assertTrue(sim_short["ok"])
        self.assertEqual(sim_short["reset_vectors_consumed"], 1)


class TestRound24StructuralVerilogHalfCycleAndCrossSim(unittest.TestCase):
    """R24 tests: restricted structural Verilog entry, half-cycle & fractional freq_div (uniform vs average),
    glitch/cascade/latch/shift diagnostics, and offline Icarus/ModelSim cross-verification."""

    def setUp(self) -> None:
        self.sid = "ut_r24_" + uuid.uuid4().hex[:8]
        self.sess = app._get_session(self.sid)
        self.addCleanup(app._delete_session, self.sid)

    @staticmethod
    def _build_mod5_74hc161_base() -> tuple[list[dict], list[dict]]:
        """Reusable mod-5 74HC161 (counts 0->1->2->3->4->0 via sync LD_N = ~(Q2 & ~Q1 & ~Q0), or simply ~Q2 since Q=4=0100)."""
        # Sync load 0 on state 4 (Q2=1 -> LD_N = ~Q2) gives exact mod-5: 0,1,2,3,4,0!
        comps = [
            {"id": "U1", "chip": "74HC161", "unit": "A"},
            {"id": "U2A", "chip": "74HC04", "unit": "A"},  # LD_N = ~Q2
        ]
        nets = [
            {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
            {"name": "RST_N", "nodes": ["RST_N", "U1.CLR_N"]},
            {"name": "VCC", "nodes": ["VCC", "U1.ENP", "U1.ENT"]},
            {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
            {"name": "Q0", "nodes": ["U1.Q0"]},
            {"name": "Q1", "nodes": ["U1.Q1"]},
            {"name": "Q2", "nodes": ["U1.Q2", "U2A.A"]},
            {"name": "Q3", "nodes": ["U1.Q3"]},
            {"name": "LD_N", "nodes": ["U2A.Y", "U1.LD_N"]},
        ]
        return comps, nets

    def _build_uniform_2p5_divider(self) -> dict[str, Any]:
        """Glitch-free uniform 2.5 divider:
        U1 (74HC161 mod-5: 0,1,2,3,4) -> P_POS = (Q==0) via ~Q2 & ~Q1 & ~Q0;
        P_NEG = 74HC74 clocked by ~CLK sampling (Q==2) = (~Q2 & Q1 & ~Q0);
        Y = P_POS | P_NEG -> half-cycle waveform 11000 11000 (exact 5 half-cycles = 2.5T, uniform!)."""
        # Using 74HC04 + 74HC10 + 74HC00 + 74HC74 + 74HC32:
        # Q0_N, Q1_N, Q2_N, CLK_N via 74HC04 (U2A..U2E)
        # S0_N = ~(Q2_N & Q1_N & Q0_N) (U3A 74HC10) -> S0 = ~S0_N (U2F 74HC04)
        # S2_N = ~(Q2_N & Q1 & Q0_N) (U3B 74HC10) -> S2 = ~(S2_N & S2_N) (U4A 74HC00)
        # U5A (74HC74, CLK=CLK_N, D=S2) -> B_NEG = U5A.Q
        # Y = S0 | B_NEG (U6A 74HC32)
        return {
            "title": "Uniform2p5Div",
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2A", "chip": "74HC04", "unit": "A"},  # Q2_N = LD_N
                {"id": "U2B", "chip": "74HC04", "unit": "B"},  # Q1_N
                {"id": "U2C", "chip": "74HC04", "unit": "C"},  # Q0_N
                {"id": "U2D", "chip": "74HC04", "unit": "D"},  # CLK_N
                {"id": "U2E", "chip": "74HC04", "unit": "E"},  # S0 = ~S0_N
                {"id": "U3A", "chip": "74HC10", "unit": "A"},  # S0_N = ~(Q2_N & Q1_N & Q0_N)
                {"id": "U3B", "chip": "74HC10", "unit": "B"},  # S2_N = ~(Q2_N & Q1 & Q0_N)
                {"id": "U4A", "chip": "74HC00", "unit": "A"},  # S2 = ~S2_N
                {"id": "U5A", "chip": "74HC74", "unit": "A"},  # negedge FF sampling S2
                {"id": "U6A", "chip": "74HC32", "unit": "A"},  # Y = S0 | B_NEG
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
            ],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK", "U2D.A"]},
                {"name": "CLK_N", "nodes": ["U2D.Y", "U5A.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1.CLR_N", "U5A.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1.ENP", "U1.ENT", "U5A.PRE_N"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "Q0", "nodes": ["U1.Q0", "U2C.A"]},
                {"name": "Q1", "nodes": ["U1.Q1", "U2B.A", "U3B.B"]},
                {"name": "Q2", "nodes": ["U1.Q2", "U2A.A"]},
                {"name": "Q2_N", "nodes": ["U2A.Y", "U1.LD_N", "U3A.A", "U3B.A"]},
                {"name": "Q1_N", "nodes": ["U2B.Y", "U3A.B"]},
                {"name": "Q0_N", "nodes": ["U2C.Y", "U3A.C", "U3B.C"]},
                {"name": "S0_N", "nodes": ["U3A.Y", "U2E.A"]},
                {"name": "S0", "nodes": ["U2E.Y", "U6A.A"]},
                {"name": "S2_N", "nodes": ["U3B.Y", "U4A.A", "U4A.B"]},
                {"name": "S2", "nodes": ["U4A.Y", "U5A.D"]},
                {"name": "B_NEG", "nodes": ["U5A.Q", "U6A.B"]},
                {"name": "Y", "nodes": ["U6A.Y"]},
            ],
        }

    def _build_average_only_2p5_divider(self) -> dict[str, Any]:
        """Rising-edge-only mod-5 pulse swallowing: Y = (Q==0) | (Q==2) -> intervals [2T, 3T] (avg 2.5T, NOT uniform!)."""
        return {
            "title": "AvgOnly2p5Div",
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2A", "chip": "74HC04", "unit": "A"},  # Q2_N = LD_N
                {"id": "U2B", "chip": "74HC04", "unit": "B"},  # Q0_N
                {"id": "U4A", "chip": "74HC00", "unit": "A"},  # ~(Q2_N & Q0_N)
                {"id": "U4B", "chip": "74HC00", "unit": "B"},  # Y = Q2_N & Q0_N = (Q==0 | Q==2)
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
            ],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1.ENP", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "Q0", "nodes": ["U1.Q0", "U2B.A"]},
                {"name": "Q2", "nodes": ["U1.Q2", "U2A.A"]},
                {"name": "Q2_N", "nodes": ["U2A.Y", "U1.LD_N", "U4A.A"]},
                {"name": "Q0_N", "nodes": ["U2B.Y", "U4A.B"]},
                {"name": "Y_N", "nodes": ["U4A.Y", "U4B.A", "U4B.B"]},
                {"name": "Y", "nodes": ["U4B.Y"]},
            ],
        }

    def _build_clock_gated_2p5_divider(self) -> dict[str, Any]:
        """Clock-gated 2.5 divider: Y = (S0 & CLK) | (S2 & ~CLK) -> half-cycles 10000 10000 (has CLOCK_GATING_GLITCH_RISK!)."""
        return {
            "title": "ClockGated2p5Div",
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2A", "chip": "74HC04", "unit": "A"},  # Q2_N = LD_N
                {"id": "U2B", "chip": "74HC04", "unit": "B"},  # Q1_N
                {"id": "U2C", "chip": "74HC04", "unit": "C"},  # Q0_N
                {"id": "U2D", "chip": "74HC04", "unit": "D"},  # CLK_N
                {"id": "U2E", "chip": "74HC04", "unit": "E"},  # S0 = ~S0_N
                {"id": "U2F", "chip": "74HC04", "unit": "F"},  # S2 = ~S2_N
                {"id": "U3A", "chip": "74HC10", "unit": "A"},  # S0_N
                {"id": "U3B", "chip": "74HC10", "unit": "B"},  # S2_N
                {"id": "U4A", "chip": "74HC00", "unit": "A"},  # P0_N = ~(S0 & CLK)
                {"id": "U4B", "chip": "74HC00", "unit": "B"},  # P2_N = ~(S2 & CLK_N)
                {"id": "U4C", "chip": "74HC00", "unit": "C"},  # Y = ~(P0_N & P2_N)
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
            ],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK", "U2D.A", "U4A.B"]},
                {"name": "CLK_N", "nodes": ["U2D.Y", "U4B.B"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1.ENP", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "Q0", "nodes": ["U1.Q0", "U2C.A"]},
                {"name": "Q1", "nodes": ["U1.Q1", "U2B.A", "U3B.B"]},
                {"name": "Q2", "nodes": ["U1.Q2", "U2A.A"]},
                {"name": "Q2_N", "nodes": ["U2A.Y", "U1.LD_N", "U3A.A", "U3B.A"]},
                {"name": "Q1_N", "nodes": ["U2B.Y", "U3A.B"]},
                {"name": "Q0_N", "nodes": ["U2C.Y", "U3A.C", "U3B.C"]},
                {"name": "S0_N", "nodes": ["U3A.Y", "U2E.A"]},
                {"name": "S0", "nodes": ["U2E.Y", "U4A.A"]},
                {"name": "S2_N", "nodes": ["U3B.Y", "U2F.A"]},
                {"name": "S2", "nodes": ["U2F.Y", "U4B.A"]},
                {"name": "P0_N", "nodes": ["U4A.Y", "U4C.A"]},
                {"name": "P2_N", "nodes": ["U4B.Y", "U4C.B"]},
                {"name": "Y", "nodes": ["U4C.Y"]},
            ],
        }

    def test_r24_structural_verilog_entry_lowering_and_security_rejections(self):
        import structural_verilog as sv

        # 1) Valid restricted structural Verilog lowers cleanly into canonical physical netlist & simulates!
        v_ok = """
        // Simple 74HC74 divide-by-2 via structural Verilog
        module div2_top (
          input wire /* clock */ CLK,
          input wire RST_N,
          output wire Q_OUT
        );
          wire q_int, qn_int;
          IC_74HC74 U1A (
            .CLK(CLK),
            .CLR_N(RST_N),
            .PRE_N(1'b1),
            .D(qn_int),
            .Q(q_int),
            .Q_N(qn_int)
          );
          assign Q_OUT = q_int;
        endmodule
        """
        r_imp, _, _ = app._execute_tool(
            "import_structural_verilog",
            {"verilog": v_ok, "validate": "sim", "cycles": 10, "assertions": [{"type": "freq_div", "output": "Q_OUT", "divisor": 2}]},
            self.sess,
        )
        self.assertTrue(r_imp["ok"], r_imp)
        self.assertEqual(r_imp.get("source_format"), "structural_verilog")
        self.assertEqual(self.sess["netlist_rev"], 1)
        self.assertEqual(self.sess["spec_validated_rev"], 1)

        # 2) mode="merge" appends a second physical gate cleanly without losing existing draft!
        v_merge = """
        output wire Q_INV;
        IC_74HC04 U2A (.A(q_int), .Y(Q_INV));
        """
        r_mrg, _, _ = app._execute_tool(
            "import_structural_verilog",
            {"verilog": v_merge, "mode": "merge", "auto_sim": False},
            self.sess,
        )
        self.assertTrue(r_mrg["ok"], r_mrg)
        cids = {c["id"] for c in self.sess["draft_netlist"]["components"]}
        self.assertEqual(cids, {"U1A", "U2A"})

        # 3) Hard security & structural rejections (behavioral, primitives, positional, port expr, logic assign)
        bad_cases = [
            ("always @(posedge CLK) q <= ~q;", "FORBIDDEN_VERILOG_CONSTRUCT"),
            ("reg q; IC_74HC04 U1A (.A(A), .Y(Y));", "FORBIDDEN_VERILOG_CONSTRUCT"),
            ("`include \"foo.v\"\nIC_74HC04 U1A (.A(A), .Y(Y));", "FORBIDDEN_VERILOG_CONSTRUCT"),
            ("initial $display(\"hi\");", "FORBIDDEN_VERILOG_CONSTRUCT"),
            ("and g1 (Y, A, B);", "FORBIDDEN_VERILOG_CONSTRUCT"),
            ("IC_74HC00 U1A (A, B, Y);", "POSITIONAL_PORT_FORBIDDEN"),
            ("IC_74HC04 U1A (.A(~A), .Y(Y));", "NON_STRUCTURAL_PORT_EXPR"),
            ("IC_74HC04 U1A (.A(A), .Y(N1)); assign Y = A & B;", "NON_STRUCTURAL_ASSIGN"),
            ("IC_74HC04 U1A (.A(A), .A(B), .Y(Y));", "DUPLICATE_INSTANCE_PIN"),
            ("IC_74HC04 U1A (.BADPIN(A), .Y(Y));", "UNKNOWN_PIN"),
            ("IC_99999 U1A (.A(A), .Y(Y));", "UNKNOWN_CHIP"),
            ("IC_74HC00 U1 (.A(A), .B(B), .Y(Y));", "MISSING_UNIT"),
        ]
        for bad_src, exp_code in bad_cases:
            with self.assertRaises(sv.StructuralVerilogError, msg=bad_src) as ctx:
                sv.parse_structural_verilog(bad_src)
            self.assertEqual(ctx.exception.code, exp_code, f"{bad_src} -> {ctx.exception.code}")

        # 4) Inventory gate enforced identically through import_structural_verilog
        sid_inv = "ut_r24_inv_" + uuid.uuid4().hex[:6]
        sess_inv = app._get_session(sid_inv)
        self.addCleanup(app._delete_session, sid_inv)
        sess_inv["inventory_overrides"] = {"74HC161": 1}
        v_over = """
        input CLK;
        IC_74HC161 U1 (.CLK(CLK), .CLR_N(1'b1), .LD_N(1'b1), .ENP(1'b1), .ENT(1'b1), .D0(1'b0), .D1(1'b0), .D2(1'b0), .D3(1'b0), .Q0(Q0));
        IC_74HC161 U2 (.CLK(CLK), .CLR_N(1'b1), .LD_N(1'b1), .ENP(1'b1), .ENT(1'b1), .D0(1'b0), .D1(1'b0), .D2(1'b0), .D3(1'b0), .Q0(Q1));
        """
        r_over, _, _ = app._execute_tool("import_structural_verilog", {"verilog": v_over}, sess_inv)
        self.assertFalse(r_over["ok"])
        self.assertEqual(r_over.get("code"), "INVENTORY_EXCEEDED")

    def test_r24_half_cycle_fractional_2p5_uniform_vs_average_and_glitches(self):
        lv = app._import_logic_verifier()

        # 1) TRUE uniform glitch-free 2.5 divider:
        nl_u = self._build_uniform_2p5_divider()
        app._sync_task_checklist(self.sess, "用 74HC161 实现 2.5 分频。")
        r_sim, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_u,
                "cycles": 20,
                "reset_cycles": 1,
                "assertions": [{"type": "freq_div", "output": "Y", "divisor": 2.5}],
            },
            self.sess,
        )
        self.assertTrue(r_sim["ok"], r_sim)
        opm = r_sim["output_period_metrics"]["Y"]
        self.assertEqual(opm["half_cycle_period"], 5)
        self.assertEqual(opm["clock_cycle_period"], 2.5)
        self.assertTrue(opm["is_fractional"])
        self.assertTrue(opm["is_uniform_rising_edges"])
        self.assertEqual(opm["uniform_divisor"], 2.5)
        self.assertIn("aliasing_warning", opm)
        self.assertFalse(r_sim.get("glitch_hazards"))
        # Fact card certifies 2.5 分频!
        fc_u = app._build_deterministic_delivery_fact_card(self.sess)
        self.assertIn("2.5 分频", fc_u)
        self.assertNotIn("2.5 分频（未验证）", fc_u)

        # Half-cycle probe via get_netlist_state works cleanly!
        r_pr, _, _ = app._execute_tool(
            "get_netlist_state",
            {"probe_signals": ["Y", "CLK"], "probe_resolution": "half_cycle", "sim_slice": {"offset": 0, "limit": 12}},
            self.sess,
        )
        self.assertTrue(r_pr["signal_probes"]["ok"], r_pr["signal_probes"])
        self.assertEqual(r_pr["signal_probes"]["resolution"], "half_cycle")
        self.assertEqual(len(r_pr["signal_probes"]["signals"]["Y"]["waveform"]), 12)

        # 2) AVERAGE-ONLY 2.5 divider (intervals [2T, 3T]) MUST FAIL uniform freq_div(2.5),
        #    and ONLY passes when require_uniform_edges=False with explicit provenance!
        sid_avg = "ut_r24_avg_" + uuid.uuid4().hex[:6]
        sess_avg = app._get_session(sid_avg)
        self.addCleanup(app._delete_session, sid_avg)
        app._sync_task_checklist(sess_avg, "用 74HC161 实现 2.5 分频。")
        nl_avg = self._build_average_only_2p5_divider()
        r_avg_fail, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_avg, "cycles": 20, "reset_cycles": 1, "assertions": [{"type": "freq_div", "output": "Y", "divisor": 2.5}]},
            sess_avg,
        )
        self.assertFalse(r_avg_fail["ok"], "Non-uniform [2T,3T] average 2.5 divider MUST fail default uniform freq_div(2.5)!")
        ff_reason = r_avg_fail["spec_check"]["results"][0]["reason"]
        self.assertIn("平均 2.5 分频", ff_reason)
        self.assertIn("不均匀", ff_reason)

        # Explicit require_uniform_edges=False on a fresh session passes average mode, marks fact card transparently,
        # and STILL does NOT certify uniform 2.5 分频 requirement!
        sid_avg2 = "ut_r24_avg2_" + uuid.uuid4().hex[:6]
        sess_avg2 = app._get_session(sid_avg2)
        self.addCleanup(app._delete_session, sid_avg2)
        app._sync_task_checklist(sess_avg2, "用 74HC161 实现 2.5 分频。")
        r_avg_ok, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_avg,
                "cycles": 20,
                "reset_cycles": 1,
                "assertions": [{"type": "freq_div", "output": "Y", "divisor": 2.5, "require_uniform_edges": False}],
            },
            sess_avg2,
        )
        self.assertTrue(r_avg_ok["ok"], r_avg_ok)
        self.assertFalse(r_avg_ok["spec_check"]["results"][0]["uniform_edges"])
        fc_avg = app._build_deterministic_delivery_fact_card(sess_avg2)
        self.assertIn("非等间隔平均分频", fc_avg)
        self.assertIn("2.5 分频（未验证）", fc_avg)

        # 3) Clock-gated 2.5 divider: half-cycle detects 2.5T (full-cycle aliased to 5T!) + CLOCK_GATING_GLITCH_RISK!
        nl_cg = self._build_clock_gated_2p5_divider()
        sim_cg = simulator.simulate_netlist(nl_cg, mode="seq", cycles=20, reset_cycles=1)
        self.assertTrue(sim_cg["ok"], sim_cg)
        opm_cg = sim_cg["output_period_metrics"]["Y"]
        self.assertEqual(opm_cg["clock_cycle_period"], 2.5)
        self.assertEqual(opm_cg["full_cycle_apparent_period"], 5)
        self.assertIn("aliasing_warning", opm_cg)
        haz_codes = {h["code"] for h in (sim_cg.get("glitch_hazards") or [])}
        self.assertIn("CLOCK_GATING_GLITCH_RISK", haz_codes)

        # 4) Float period(2.5) rejected in precheck with clear freq_div hint!
        pre_f = lv.precheck_spec_assertions(nl_u, [{"type": "period", "expected": 2.5}])
        self.assertFalse(pre_f["ok"])
        self.assertIn("freq_div", pre_f["errors"][0]["error"])

        # 5) Anti-weakening: cannot downgrade half_cycle->cycle or uniform->average on model correction!
        app._sync_task_checklist(self.sess, "测试辅助输出")
        ob_hc = {"type": "output_sequence", "source": "model", "assertion": {"type": "output_sequence", "output": "Y", "expected": "1100011000", "resolution": "half_cycle"}}
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_hc,
                [{"type": "output_sequence", "output": "Y", "expected": "1010010100", "resolution": "cycle"}],
                sess=self.sess,
                elec_fp="fp_hc",
                spec_check=None,
            )
        )
        ob_fd = {"type": "freq_div", "source": "model", "assertion": {"type": "freq_div", "output": "Y", "divisor": 2.5, "require_uniform_edges": True}}
        self.assertIsNone(
            app._find_valid_model_correction(
                ob_fd,
                [{"type": "freq_div", "output": "Y", "divisor": 2.5, "require_uniform_edges": False}],
                sess=self.sess,
                elec_fp="fp_fd",
                spec_check=None,
            )
        )

    def test_r24_general_diagnostics_async_cascade_latch_coupling_and_shift_dir(self):
        # 1) Async 74HC74 cascade: Q->CLK counts DOWN, Q_N->CLK counts UP!
        for trig_pin, exp_dir in (("Q", "down"), ("Q_N", "up")):
            nl_ac = {
                "title": f"Async_{exp_dir}",
                "components": [
                    {"id": "U1A", "chip": "74HC74", "unit": "A"},
                    {"id": "U1B", "chip": "74HC74", "unit": "B"},
                ],
                "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
                "outputs": [{"name": "Q0", "net": "Q0"}, {"name": "Q1", "net": "Q1"}],
                "nets": [
                    {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
                    {"name": "RST_N", "nodes": ["RST_N", "U1A.CLR_N", "U1B.CLR_N"]},
                    {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N", "U1B.PRE_N"]},
                    {"name": "Q0", "nodes": ["U1A.Q"] + (["U1B.CLK"] if trig_pin == "Q" else [])},
                    {"name": "Q0_N", "nodes": ["U1A.Q_N", "U1A.D"] + (["U1B.CLK"] if trig_pin == "Q_N" else [])},
                    {"name": "Q1", "nodes": ["U1B.Q"]},
                    {"name": "Q1_N", "nodes": ["U1B.Q_N", "U1B.D"]},
                ],
            }
            sim_ac = simulator.simulate_netlist(nl_ac, mode="seq", cycles=12, reset_cycles=1)
            ac_list = (sim_ac.get("event_diagnostics") or {}).get("async_cascades") or []
            self.assertEqual(len(ac_list), 1, ac_list)
            self.assertEqual(ac_list[0]["observed_direction"], exp_dir, ac_list)

        # 2) Bistable RS latch with single shared input SW -> flags BISTABLE_LATCH_INPUT_COUPLING!
        nl_rs_bad = {
            "title": "BadRSLatch",
            "components": [
                {"id": "U1A", "chip": "74HC00", "unit": "A"},
                {"id": "U1B", "chip": "74HC00", "unit": "B"},
                {"id": "U2A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [{"name": "SW", "kind": "signal", "default": 0}],
            "outputs": [{"name": "Q", "net": "Q"}],
            "nets": [
                {"name": "SW", "nodes": ["SW", "U1A.A", "U2A.A"]},
                {"name": "SW_N", "nodes": ["U2A.Y", "U1B.A"]},
                {"name": "Q", "nodes": ["U1A.Y", "U1B.B"]},
                {"name": "Q_N", "nodes": ["U1B.Y", "U1A.B"]},
            ],
        }
        sim_rs = simulator.simulate_netlist(nl_rs_bad, mode="seq", cycles=4, reset_cycles=0)
        bist = (sim_rs.get("event_diagnostics") or {}).get("bistable_latch_checks") or []
        self.assertTrue(any(b.get("code") == "BISTABLE_LATCH_INPUT_COUPLING" for b in bist), bist)

        # 3) Shift pattern direction detection (right vs left)
        s_right = simulator._detect_shift_group_direction({"L0": "01110111", "L1": "10111011", "L2": "11011101", "L3": "11101110"})
        self.assertEqual(s_right[0]["observed_shift_direction"], "increasing_index_right")
        s_left = simulator._detect_shift_group_direction({"L0": "11101110", "L1": "11011101", "L2": "10111011", "L3": "01110111"})
        self.assertEqual(s_left[0]["observed_shift_direction"], "decreasing_index_left")

    def test_r24_external_verilog_cross_sim_detection_strict_parsing_and_glitches(self):
        import verilog_cross_sim as vcs

        # 1) Detection priority: env var > bundled runtime/iverilog/bin > PATH!
        with tempfile.TemporaryDirectory(prefix="dla_vcs_prio_") as td:
            td_p = Path(td)
            bundled = td_p / "runtime" / "iverilog" / "bin"
            bundled.mkdir(parents=True)
            (bundled / "iverilog.exe").write_text("stub", encoding="utf-8")
            (bundled / "vvp.exe").write_text("stub", encoding="utf-8")
            env_bin = td_p / "env_iv.exe"
            env_bin.write_text("stub", encoding="utf-8")
            with patch.object(vcs, "_BUNDLED_IVERILOG_BIN", bundled), patch.object(vcs.shutil, "which", return_value="C:\\path\\iverilog.exe"):
                with patch.dict(os.environ, {"DLA_IVERILOG_BIN": "", "DLA_VVP_BIN": ""}):
                    det_b = vcs.detect_external_simulators()
                    self.assertTrue(det_b["iverilog"]["available"])
                    self.assertEqual(Path(det_b["iverilog"]["iverilog"]), bundled / "iverilog.exe")
                with patch.dict(os.environ, {"DLA_IVERILOG_BIN": str(env_bin), "DLA_VVP_BIN": ""}):
                    det_e = vcs.detect_external_simulators()
                    self.assertEqual(Path(det_e["iverilog"]["iverilog"]), env_bin)

        # 2) Missing backend returns honest unverified (never fakes pass, never crashes simulate_netlist!)
        nl_u = self._build_uniform_2p5_divider()
        with patch.object(
            vcs,
            "detect_external_simulators",
            return_value={"iverilog": {"available": False}, "modelsim": {"available": False}},
        ):
            r_unv, _, _ = app._execute_tool(
                "simulate_netlist",
                {"netlist": nl_u, "cycles": 12, "reset_cycles": 1, "cross_verify": True},
                self.sess,
            )
            self.assertTrue(r_unv["ok"], r_unv)
            self.assertEqual(r_unv["cross_verify"]["status"], "unverified")
            self.assertFalse(r_unv["cross_verify"]["available"])
            fc_unv = app._build_deterministic_delivery_fact_card(self.sess)
            self.assertIn("专业事件仿真交叉验证", fc_unv)
            self.assertIn("未验证", fc_unv)

        # 3) Unsupported chip (CD4007) explicitly rejected as unverified
        nl_cd = {
            "title": "CD4007Test",
            "components": [{"id": "U1", "chip": "CD4007", "unit": "A"}],
            "inputs": [{"name": "A", "kind": "signal", "default": 0}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [{"name": "A", "nodes": ["A", "U1.G_INV"]}, {"name": "Y", "nodes": ["U1.D_INV"]}],
        }
        cv_cd = vcs.run_external_verilog_cross_verify(nl_cd)
        self.assertEqual(cv_cd["status"], "unverified")
        self.assertFalse(cv_cd["supported"])
        self.assertIn("CD4007", cv_cd["unsupported_chips"])

        # 4) Sanitized testbench generation (no raw netlist string injection!)
        nl_adv = copy.deepcopy(nl_u)
        nl_adv["title"] = "Evil; $finish; endmodule"
        tb_src, meta = vcs.generate_trusted_verilog_testbench(nl_adv, cycles=6, reset_cycles=1)
        self.assertNotIn("Evil", tb_src)
        self.assertEqual(meta["outputs"], ["Y"])
        self.assertIn("module _dla_74hc161", tb_src)

        # 5) Strict two-phase output parser (handles Icarus + ModelSim `# ` prefix; rejects missing/truncated/X/Z/mismatch; detects glitches!)
        ok_stdout = "# HC 0 0 1\n# HC 1 1 1\n# HC 2 0 0\n# HC 3 1 0\n"
        p_ok = vcs.parse_verilog_sim_output(ok_stdout, ["Y"], builtin_half_cycle_sequences={"Y": "1100"}, expected_half_cycles=4)
        self.assertEqual(p_ok["status"], "verified_match")
        self.assertTrue(p_ok["matches_builtin"])

        # Missing sample -> unverified (NEVER pass!)
        p_miss = vcs.parse_verilog_sim_output("HC 0 0 1\nHC 1 1 1\nHC 3 1 0\n", ["Y"], builtin_half_cycle_sequences={"Y": "1100"}, expected_half_cycles=4)
        self.assertEqual(p_miss["status"], "unverified")
        self.assertFalse(p_miss["matches_builtin"])
        self.assertEqual(p_miss["missing_half_cycles"], [2])

        # Output truncated -> unverified
        p_tr = vcs.parse_verilog_sim_output(ok_stdout, ["Y"], builtin_half_cycle_sequences={"Y": "1100"}, expected_half_cycles=4, output_truncated=True)
        self.assertEqual(p_tr["status"], "unverified")

        # Unknown X in external sim -> mismatch (NEVER pass!)
        p_x = vcs.parse_verilog_sim_output("HC 0 0 1\nHC 1 1 X\nHC 2 0 0\nHC 3 1 0\n", ["Y"], builtin_half_cycle_sequences={"Y": "1100"}, expected_half_cycles=4)
        self.assertEqual(p_x["status"], "mismatch")
        self.assertFalse(p_x["matches_builtin"])
        self.assertTrue(p_x["unknown_outputs"])

        # Glitch detected -> verified_with_glitches
        p_gl = vcs.parse_verilog_sim_output(ok_stdout + "GLITCH 0 308 15 0 1 0\n", ["Y"], builtin_half_cycle_sequences={"Y": "1100"}, expected_half_cycles=4)
        self.assertEqual(p_gl["status"], "verified_with_glitches")
        self.assertEqual(p_gl["glitch_count"], 1)
        self.assertEqual(p_gl["glitches"][0]["width_ns"], 15)

        # Simulated external mismatch MUST block simulate_netlist with CROSS_VERIFY_MISMATCH!
        with patch.object(
            vcs,
            "run_external_verilog_cross_verify",
            return_value={
                "status": "mismatch",
                "available": True,
                "supported": True,
                "backend": "iverilog",
                "matches_builtin": False,
                "mismatches": [{"output": "Y", "first_mismatch_half_cycle": 1, "builtin": "1", "external": "0"}],
            },
        ):
            r_mm, _, _ = app._execute_tool(
                "simulate_netlist",
                {"netlist": nl_u, "cycles": 12, "reset_cycles": 1, "cross_verify": True},
                self.sess,
            )
            self.assertFalse(r_mm["ok"])
            self.assertEqual(r_mm.get("code"), "CROSS_VERIFY_MISMATCH")

    def test_r24_codex_review_regressions_and_real_iverilog_when_present(self):
        import structural_verilog as sv
        import verilog_cross_sim as vcs

        # 1) Structural Verilog Codex #4 regressions:
        #    - #(.UNIT("A"), .LABEL("G1")) balanced paren parsing works!
        nl_param = sv.parse_structural_verilog("""
            input A, B;
            output Y;
            IC_74HC00 #(.UNIT("B"), .LABEL("G_NAND")) U1 (.A(A), .B(B), .Y(Y));
        """)
        self.assertEqual(nl_param["components"][0]["unit"], "B")
        self.assertEqual(nl_param["components"][0]["label"], "G_NAND")

        #    - 74HC48 exact case-sensitive .A vs .a coexist without collision, while duplicate .A or .VCC rejected!
        nl_48 = sv.parse_structural_verilog("""
            input A0, B0, C0, D0;
            output sa;
            IC_74HC48 U1 (.A(A0), .B(B0), .C(C0), .D(D0), .LT_N(1'b1), .RBI_N(1'b1), .BI_RBO_N(1'b1), .a(sa));
        """)
        self.assertEqual(len(nl_48["components"]), 1)

        for bad_v, code_v in [
            ("input A, B; output Y; IC_74HC04 U1A (.A(A), .Y(Y)); assign Y = A; assign Y = B;", "DUPLICATE_ASSIGN_TARGET"),
            ("input A; output Y; IC_74HC04 U1A (.A(A), .Y(N1)); assign A = N1;", "ASSIGN_TO_INPUT"),
            ("input A; output Y; wire w; IC_74HC04 U1A (.A(A), .Y(w)); assign w = A; assign Y = w;", "ALIAS_MULTI_DRIVER"),
            ("input A; output Y; wire u, v; IC_74HC04 U1A (.A(A), .Y(Y)); assign u = v; assign v = u;", "CYCLIC_ALIAS"),
            ("input A; output Y; wire u; IC_74HC04 U1A (.A(A), .Y(Y)); assign u = u;", "CYCLIC_ALIAS"),
            ("input A; wire [3:0] x; wire x_1; IC_74HC04 U1A (.A(x[1]), .Y(Y));", "BUS_SCALAR_NAME_COLLISION"),
            ("input A; wire [3:0] x; IC_74HC04 U1A (.A(x[4]), .Y(Y));", "BUS_INDEX_OUT_OF_RANGE"),
            ("input A; wire [3:0] x; IC_74HC04 U1A (.A(x), .Y(Y));", "BARE_VECTOR_IN_SCALAR_PORT"),
            ("input A; output Y; IC_74HC04 U1A (.VCC(1'b1), .VCC(1'b1), .A(A), .Y(Y));", "DUPLICATE_INSTANCE_PIN"),
            ("input A; output Y; IC_74HC48 U1 (.A(A), .A(A), .a(Y));", "DUPLICATE_INSTANCE_PIN"),
        ]:
            with self.assertRaises(sv.StructuralVerilogError, msg=bad_v) as ctx:
                sv.parse_structural_verilog(bad_v)
            self.assertEqual(ctx.exception.code, code_v, f"{bad_v} -> {ctx.exception.code}")

        #    - Verilog import CANNOT bypass unresolved session_failed_obligations!
        sid_ob = "ut_r24_ob_" + uuid.uuid4().hex[:6]
        sess_ob = app._get_session(sid_ob)
        self.addCleanup(app._delete_session, sid_ob)
        app._sync_task_checklist(sess_ob, "用 74HC161 实现 2.5 分频")
        sess_ob["session_failed_obligations"] = [{
            "sig": "dummy_ob",
            "type": "freq_div",
            "source": "requirement",
            "assertion": {"type": "freq_div", "output": "Y", "divisor": 2.5},
            "min_cycles": 12,
        }]
        r_vob, _, _ = app._execute_tool(
            "import_structural_verilog",
            {"verilog": "input CLK; output Y; IC_74HC74 U1A (.CLK(CLK), .PRE_N(1'b1), .CLR_N(1'b1), .D(QN), .Q(Y), .Q_N(QN));", "auto_sim": True},
            sess_ob,
        )
        self.assertTrue(r_vob["ok"])
        self.assertEqual(len(sess_ob["session_failed_obligations"]), 1)
        self.assertFalse(r_vob["verification"]["delivery_allowed"])

        # 2) Codex #5 regressions: O(N) performance on '0'*999+'1', X/Z rejection, single-edge changes_on_both_clock_phases=False,
        #    and half_cycle output_sequence NOT substituting for required full-cycle sequence!
        t0 = time.monotonic()
        p_perf, _ = simulator.find_steady_minimal_period("0" * 999 + "1", min_periods=2)
        self.assertIsNone(p_perf)
        self.assertLess(time.monotonic() - t0, 0.25, "KMP steady period detector MUST be O(N) (<0.25s on 1000 chars)!")
        # Leading X/Z in run phase MUST be conservatively rejected!
        self.assertEqual(simulator.find_steady_minimal_period("XX110001100011000", min_periods=2), (None, 0))
        # Single rising-edge div-2 (hc: 01 10 01 10...) has changes_on_both_clock_phases == False!
        m_div2 = simulator._analyze_output_period_metrics({"Q": "011001100110"}, {"Q": "010101"})
        self.assertFalse(m_div2["Q"]["changes_on_both_clock_phases"])
        self.assertEqual(m_div2["Q"]["clock_cycle_period"], 2)
        # Half-cycle output_sequence MUST NOT satisfy required full-cycle Lab 6 sequence evidence!
        sid_hc6 = "ut_r24_hc6_" + uuid.uuid4().hex[:6]
        sess_hc6 = app._get_session(sid_hc6)
        self.addCleanup(app._delete_session, sid_hc6)
        app._record_verified_sequences_from_assertions(
            sess_hc6,
            "fp_test",
            [{"type": "output_sequence", "output": "Y", "expected": "01100011", "resolution": "half_cycle"}],
            {"results": [{"status": "PASS", "output": "Y", "sampling": "contiguous"}]},
        )
        self.assertEqual(sess_hc6.get("verified_output_sequences", {}).get("fp_test") or [], [])

        # 3) Codex #2 & #3 regressions: strict preconditions (missing builtin / empty outputs / cycles>256 / X vector / manual clock / SW unsupported)
        nl_ff = {
            "title": "ToggleFF74",
            "components": [{"id": "U1A", "chip": "74HC74", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": "Q", "net": "Q"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N", "U1A.CLR_N"]},
                {"name": "Q", "nodes": ["U1A.Q"]},
                {"name": "QN", "nodes": ["U1A.Q_N", "U1A.D"]},
            ],
        }
        self.assertEqual(vcs.run_external_verilog_cross_verify(nl_ff, builtin_half_cycle_sequences=None)["status"], "unverified")
        self.assertEqual(vcs.run_external_verilog_cross_verify(nl_ff, cycles=300, builtin_half_cycle_sequences={"Q": "01" * 300})["status"], "unverified")
        self.assertEqual(vcs.run_external_verilog_cross_verify(nl_ff, cycles=4, vectors=[{"CLK": 1}], builtin_half_cycle_sequences={"Q": "01010101"})["status"], "unverified")
        self.assertEqual(vcs.run_external_verilog_cross_verify(nl_ff, cycles=4, vectors=[{"A": "X"}], builtin_half_cycle_sequences={"Q": "01010101"})["status"], "unverified")
        # SW explicitly unsupported; EVERY chip in TRUSTED_VERILOG_CHIPS has exact 1-to-1 pin match with _TRUSTED_VERILOG_LIB!
        self.assertNotIn("SW", vcs.TRUSTED_VERILOG_CHIPS)
        for cname in sorted(vcs.TRUSTED_VERILOG_CHIPS):
            ch = chips.CHIPS[cname]
            u0 = next(iter(ch["units"].values()))
            mod_re = re.search(rf"module\s+_dla_{cname.lower()}\s*\((.*?)\);", vcs._TRUSTED_VERILOG_LIB, re.DOTALL)
            self.assertIsNotNone(mod_re, f"Missing Verilog module for {cname}")
            v_ports = set(re.findall(r"(?:input|output|inout)\s+(?:wire|reg)\s+([A-Za-z_][A-Za-z0-9_]*)", mod_re.group(1)))
            self.assertEqual(v_ports, set(u0.keys()), f"Pin mismatch between chips.py and Verilog lib for {cname}")

        # 4) Real local Icarus Verilog check (uses SOURCE_ROOT/runtime/iverilog/bin if present; skipped gracefully if absent!)
        real_bundled = SOURCE_ROOT / "runtime" / "iverilog" / "bin"
        with patch.object(vcs, "_BUNDLED_IVERILOG_BIN", real_bundled):
            det_real = vcs.detect_external_simulators()
            if det_real["iverilog"]["available"]:
                # 4a) Default reset_cycles=1 toggling 74HC74 (D=Q_N, PRE_N=CLR_N=1): MUST match built-in 0110... bit-for-bit!
                sim_ff = simulator.simulate_netlist(nl_ff, mode="seq", cycles=8, reset_cycles=1)
                self.assertTrue(sim_ff["ok"], sim_ff)
                cv_ff = vcs.run_external_verilog_cross_verify(
                    nl_ff,
                    backend="iverilog",
                    cycles=8,
                    reset_cycles=1,
                    builtin_half_cycle_sequences=sim_ff["half_cycle_sequences"],
                )
                self.assertEqual(cv_ff["status"], "verified_match", cv_ff)
                self.assertTrue(cv_ff["matches_builtin"], cv_ff)
                self.assertEqual(cv_ff["half_cycle_sequences"]["Q"], sim_ff["half_cycle_sequences"]["Q"])

                # 4b) Glitch-free uniform 2.5 divider: exact match + 0 glitches!
                nl_u = self._build_uniform_2p5_divider()
                sim_u = simulator.simulate_netlist(nl_u, mode="seq", cycles=16, reset_cycles=1)
                cv_u = vcs.run_external_verilog_cross_verify(
                    nl_u,
                    backend="iverilog",
                    cycles=16,
                    reset_cycles=1,
                    builtin_half_cycle_sequences=sim_u["half_cycle_sequences"],
                )
                self.assertEqual(cv_u["status"], "verified_match", cv_u)
                self.assertEqual(cv_u["glitch_count"], 0, cv_u)

                # 4c) Clock-gated 2.5 divider: steady two-phase matches, AND real iverilog detects gate-delay glitch in ns!
                nl_cg = self._build_clock_gated_2p5_divider()
                sim_cg = simulator.simulate_netlist(nl_cg, mode="seq", cycles=16, reset_cycles=1)
                cv_cg = vcs.run_external_verilog_cross_verify(
                    nl_cg,
                    backend="iverilog",
                    cycles=16,
                    reset_cycles=1,
                    builtin_half_cycle_sequences=sim_cg["half_cycle_sequences"],
                )
                self.assertEqual(cv_cg["status"], "verified_with_glitches", cv_cg)
                self.assertGreater(cv_cg["glitch_count"], 0, cv_cg)
                # Confirm width_ns is reported in nanoseconds (e.g. 1..44 ns), NOT picoseconds (e.g. 15000)!
                self.assertLess(cv_cg["glitches"][0]["width_ns"], 45, cv_cg["glitches"])

                # 4d) Compile ALL 29 trusted Verilog library models together under iverilog -g2005!
                with tempfile.TemporaryDirectory(prefix="dla_lib_chk_") as td_lib:
                    lib_v = Path(td_lib) / "lib.v"
                    lib_out = Path(td_lib) / "lib.vvp"
                    lib_v.write_text(vcs._TRUSTED_VERILOG_LIB, encoding="utf-8")
                    rc_lib, out_lib, err_lib, _ = vcs._run_hidden_subproc(
                        [str(det_real["iverilog"]["iverilog"]), "-g2005", "-o", str(lib_out), str(lib_v)],
                        cwd=td_lib,
                        timeout_s=15,
                    )
                    self.assertEqual(rc_lib, 0, f"Trusted Verilog lib failed to compile: {err_lib or out_lib}")

    def test_r24_2_false_pass_elimination_duty_guards_and_decimal_clause_split(self):
        import logic_verifier as lv
        import verilog_cross_sim as vcs

        # 1) 74HC74 div-2 with half-cycle expected="01100110" under "实现 4 分频" MUST NOT certify "4 分频"!
        nl_div2 = {
            "title": "Div2FF",
            "components": [{"id": "U1A", "chip": "74HC74", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N", "U1A.CLR_N"]},
                {"name": "Y", "nodes": ["U1A.Q"]},
                {"name": "QN", "nodes": ["U1A.Q_N", "U1A.D"]},
            ],
        }
        sid4 = "ut_r242_div4_" + uuid.uuid4().hex[:6]
        sess4 = app._get_session(sid4)
        self.addCleanup(app._delete_session, sid4)
        app._sync_task_checklist(sess4, "用 74HC74 实现 4 分频")
        r_hc, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_div2,
                "cycles": 10,
                "reset_cycles": 1,
                "assertions": [{"type": "output_sequence", "output": "Y", "expected": "01100110", "resolution": "half_cycle"}],
            },
            sess4,
        )
        self.assertTrue(r_hc["ok"], r_hc)
        card4 = app._build_deterministic_delivery_fact_card(sess4)
        self.assertIn("4 分频（未验证）", card4, card4)
        self.assertNotIn("已由仿真验证的题目要求**：4 分频", card4, card4)

        # 2) Multi-pulse "1010010100" (2 pulses per 5 half-cycles), half-cycle "01100110" under div-4,
        #    transient-then-stalled "1100011000" + "0"*20 (P0-01!), filtered sampling, and when_inputs MUST NOT certify freq_div;
        #    clean sustained uniform "1100011000" * 4 DOES!
        def _eval_seq_for_div(
            seq_str: str,
            div_label: str,
            *,
            actual_hc: str | None = None,
            resolution: str = "half_cycle",
            sampling: str = "contiguous",
            when_inputs: dict | None = None,
        ) -> tuple[list[str], list[str]]:
            s_tmp = app._new_session_fields()
            s_tmp["draft_netlist"] = nl_div2
            s_tmp["netlist_rev"] = 1
            s_tmp["validated_rev"] = 1
            s_tmp["spec_validated_rev"] = 1
            s_tmp["artifacts"] = {"erc": {"ok": True}}
            app._sync_task_checklist(s_tmp, f"实现 {div_label} 分频")
            fp_tmp = app._canonical_netlist_fp(nl_div2)
            a_item: dict = {"type": "output_sequence", "output": "Y", "expected": seq_str, "resolution": resolution, "sampling": sampling, "contains": True}
            if when_inputs:
                a_item["when_inputs"] = when_inputs
            s_tmp["verified_assertions_by_fp"] = {fp_tmp: [{"assertion": a_item, "task_epoch": s_tmp["task_epoch"]}]}
            sim_mock = {"mode": "sequential", "cycle_info": {}, "half_cycle_sequences": {"Y": actual_hc if actual_hc is not None else seq_str}}
            return app._evaluate_requirement_coverage(s_tmp, nl_div2, sim_mock)

        # P0-01 exact GPT counterexample: 2 good periods then permanently flat '0'*20 MUST NOT certify 2.5 分频!
        ver_stall, unv_stall = _eval_seq_for_div("1100011000", "2.5", actual_hc="1100011000" + "0" * 20)
        self.assertFalse(any("2.5 分频" in x for x in ver_stall), (ver_stall, unv_stall))
        self.assertTrue(any("2.5 分频" in x for x in unv_stall), (ver_stall, unv_stall))

        ver_mp, unv_mp = _eval_seq_for_div("1010010100", "2.5", actual_hc="1010010100" * 3)
        self.assertFalse(any("2.5 分频" in x for x in ver_mp), (ver_mp, unv_mp))
        self.assertTrue(any("2.5 分频" in x for x in unv_mp), (ver_mp, unv_mp))

        ver_d4, unv_d4 = _eval_seq_for_div("01100110", "4", actual_hc="01100110" * 3)
        self.assertFalse(any("4 分频" in x for x in ver_d4), (ver_d4, unv_d4))

        ver_flt, unv_flt = _eval_seq_for_div("1100011000", "2.5", actual_hc="1100011000" * 3, sampling="filtered")
        self.assertFalse(any("2.5 分频" in x for x in ver_flt), (ver_flt, unv_flt))

        ver_wi, unv_wi = _eval_seq_for_div("1100011000", "2.5", actual_hc="1100011000" * 3, when_inputs={"EN": 1})
        self.assertFalse(any("2.5 分频" in x for x in ver_wi), (ver_wi, unv_wi))

        ver_ok25, unv_ok25 = _eval_seq_for_div("1100011000", "2.5", actual_hc="1100011000" * 3)
        self.assertTrue(any("2.5 分频" in x for x in ver_ok25), (ver_ok25, unv_ok25))

        # 3) Half-cycle output_sequence MUST NOT bleed into full-cycle lamp_count / lamp_pattern / shift_dir coverage!
        sid_lm = "ut_r242_lm_" + uuid.uuid4().hex[:6]
        sess_lm = app._get_session(sid_lm)
        self.addCleanup(app._delete_session, sid_lm)
        app._sync_task_checklist(sess_lm, "设计 4 路彩灯循环左移，每次亮 1 盏灯")
        r_lm, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_div2,
                "cycles": 10,
                "reset_cycles": 1,
                "assertions": [{"type": "output_sequence", "output": "Y", "expected": "01100110", "resolution": "half_cycle"}],
            },
            sess_lm,
        )
        self.assertTrue(r_lm["ok"], r_lm)
        ver_lm, unv_lm = app._evaluate_requirement_coverage(sess_lm, sess_lm["draft_netlist"], sess_lm["last_sim"])
        self.assertFalse(any(("彩灯" in x or "左移" in x) for x in ver_lm), (ver_lm, unv_lm))
        self.assertTrue(any(("彩灯" in x or "左移" in x) for x in unv_lm), (ver_lm, unv_lm))

        # 4) Direct strict freq_div on real uniform 2.5 divider STILL certifies "2.5 分频" cleanly!
        nl_u = self._build_uniform_2p5_divider()
        sid_u = "ut_r242_2p5_" + uuid.uuid4().hex[:6]
        sess_u = app._get_session(sid_u)
        self.addCleanup(app._delete_session, sid_u)
        app._sync_task_checklist(sess_u, "2. 用 74HC161 实现 2.5 分频，输出占空比尽量均匀。")
        # Decimal point in "2.5 分频" MUST NOT split into bogus clauses!
        ext_u = sess_u["task_requirements"]["extracted_requirements"]
        self.assertTrue(
            any(r["kind"] == "freq_div" and abs(float((r.get("params") or {}).get("divisor", 0)) - 2.5) < 1e-6 for r in ext_u),
            ext_u,
        )
        self.assertFalse(any(str(r.get("label") or "").startswith("5") for r in ext_u), ext_u)
        with patch.object(
            vcs,
            "run_external_verilog_cross_verify",
            return_value={"status": "verified_match", "available": True, "supported": True, "backend": "iverilog", "matches_builtin": True, "glitch_count": 0},
        ):
            r_2p5, _, _ = app._execute_tool(
                "simulate_netlist",
                {
                    "netlist": nl_u,
                    "cycles": 16,
                    "reset_cycles": 1,
                    "assertions": [{"type": "freq_div", "output": "Y", "divisor": 2.5, "duty_cycle": 0.4, "duty_tolerance": 0.05}],
                },
                sess_u,
            )
        self.assertTrue(r_2p5["ok"], r_2p5)
        card_u = app._build_deterministic_delivery_fact_card(sess_u)
        self.assertIn("2.5 分频", card_u)
        self.assertNotIn("2.5 分频（未验证）", card_u)

        # 5) Strict duty_tolerance & duty_cycle validation in BOTH precheck and evaluator!
        sim_u = simulator.simulate_netlist(nl_u, mode="seq", cycles=16, reset_cycles=1)
        for bad_tol in (True, False, -0.01, float("inf"), float("nan"), 2.0, 0.51, "abc"):
            a_bad = [{"type": "freq_div", "output": "Y", "divisor": 2.5, "duty_cycle": 0.4, "duty_tolerance": bad_tol}]
            self.assertFalse(lv.precheck_spec_assertions(nl_u, a_bad)["ok"], f"precheck accepted duty_tolerance={bad_tol!r}")
            self.assertEqual(lv.evaluate_spec_assertions(sim_u, a_bad)["status"], "SPEC_FAIL", f"eval accepted duty_tolerance={bad_tol!r}")
        for bad_dc in (True, False, 0.0, 1.0, -0.2, float("inf"), float("nan")):
            a_bad_dc = [{"type": "freq_div", "output": "Y", "divisor": 2.5, "duty_cycle": bad_dc}]
            self.assertFalse(lv.precheck_spec_assertions(nl_u, a_bad_dc)["ok"], f"precheck accepted duty_cycle={bad_dc!r}")
            self.assertEqual(lv.evaluate_spec_assertions(sim_u, a_bad_dc)["status"], "SPEC_FAIL", f"eval accepted duty_cycle={bad_dc!r}")

        # 6) Model assertion correction MUST NOT delete duty_cycle or widen duty_tolerance on freq_div!
        sid_mc = "ut_r242_mc_" + uuid.uuid4().hex[:6]
        sess_mc = app._get_session(sid_mc)
        self.addCleanup(app._delete_session, sid_mc)
        sess_mc["initial_user_request"] = "帮我搭个简单测试电路"
        sess_mc["full_requirement_text"] = "帮我搭个简单测试电路"
        app._sync_task_checklist(sess_mc, "帮我搭个简单测试电路")
        orig_fd = {"type": "freq_div", "output": "Y", "divisor": 2.5, "duty_cycle": 0.5, "duty_tolerance": 0.05}
        ob_fd = {"sig": "fd_sig", "type": "freq_div", "source": "model", "assertion": orig_fd}
        cand_drop_dc = {"type": "freq_div", "output": "Y", "divisor": 2.5}
        cand_change_dc = {"type": "freq_div", "output": "Y", "divisor": 2.5, "duty_cycle": 0.4, "duty_tolerance": 0.05}
        cand_widen_tol = {"type": "freq_div", "output": "Y", "divisor": 2.5, "duty_cycle": 0.5, "duty_tolerance": 0.2}
        cand_tighten = {"type": "freq_div", "output": "Y", "divisor": 2.5, "duty_cycle": 0.5, "duty_tolerance": 0.02}
        self.assertIsNone(app._find_valid_model_correction(ob_fd, [cand_drop_dc], sess=sess_mc, elec_fp="fp1", spec_check=None))
        self.assertIsNone(app._find_valid_model_correction(ob_fd, [cand_change_dc], sess=sess_mc, elec_fp="fp1", spec_check=None))
        self.assertIsNone(app._find_valid_model_correction(ob_fd, [cand_widen_tol], sess=sess_mc, elec_fp="fp1", spec_check=None))
        self.assertEqual(
            app._find_valid_model_correction(ob_fd, [cand_tighten], sess=sess_mc, elec_fp="fp1", spec_check=None),
            cand_tighten,
        )

    def test_r24_2_cross_verify_revocation_persistence_auto_freq_div_and_verilog_parity(self):
        import verilog_cross_sim as vcs

        nl_u = self._build_uniform_2p5_divider()
        sid = "ut_r242_cv_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)

        # 1) Built-in SPEC_PASS + render_schematic (SVG produced)
        r_sim0, _, m_sim0 = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_u,
                "cycles": 16,
                "reset_cycles": 1,
                "assertions": [{"type": "period", "expected": 5}],
            },
            sess,
        )
        self.assertTrue(r_sim0["ok"], r_sim0)
        self.assertEqual(m_sim0["spec_status"], "SPEC_PASS")
        r_ren0, _, _ = app._execute_tool("render_schematic", {}, sess)
        self.assertTrue(r_ren0["ok"], r_ren0)
        self.assertEqual(sess["rendered_rev"], sess["netlist_rev"])
        self.assertTrue(bool(sess["artifacts"].get("svg")))

        # 2) Same netlist hits cross_verify mismatch -> revokes SVG/wiring, forces SPEC_FAIL on meta/spec_check/fact card!
        with patch.object(
            vcs,
            "run_external_verilog_cross_verify",
            return_value={
                "status": "mismatch",
                "available": True,
                "supported": True,
                "backend": "iverilog",
                "matches_builtin": False,
                "mismatches": [{"output": "Y", "first_mismatch_half_cycle": 3, "builtin": "1", "external": "0"}],
            },
        ):
            r_mm, art_mm, meta_mm = app._execute_tool(
                "simulate_netlist",
                {
                    "cycles": 16,
                    "reset_cycles": 1,
                    "assertions": [{"type": "period", "expected": 5}],
                    "cross_verify": True,
                },
                sess,
            )
        self.assertFalse(r_mm["ok"])
        self.assertEqual(r_mm.get("code"), "CROSS_VERIFY_MISMATCH")
        self.assertEqual(r_mm["validation_status"], "SPEC_FAIL")
        self.assertEqual(r_mm["spec_check"]["status"], "SPEC_FAIL")
        self.assertFalse(meta_mm["ok"])
        self.assertEqual(meta_mm["spec_status"], "SPEC_FAIL")
        self.assertEqual(sess["rendered_rev"], -1)
        self.assertEqual(sess["artifacts"].get("svg"), "")
        self.assertIsNone(sess["artifacts"].get("wiring"))
        self.assertEqual((art_mm or {}).get("svg"), "")
        self.assertIn("未通过", app._build_deterministic_delivery_fact_card(sess))

        # 3) Persist to disk & reload -> omitting cross_verify on same circuit MUST STILL FAIL & block render!
        sess["messages"] = [{"role": "user", "content": "测试交叉验证持久化", "turn_id": "t_cv"}]
        snap = app._snapshot_session(sess)
        app._persist_session_snapshot(sid, snap)
        reloaded = app._load_session_from_disk(sid)
        self.assertIsNotNone(reloaded)
        self.assertTrue(bool(reloaded.get("cross_verify_mismatches")))

        r_bypass, _, meta_bypass = app._execute_tool(
            "simulate_netlist",
            {"cycles": 16, "reset_cycles": 1, "assertions": [{"type": "period", "expected": 5}]},
            reloaded,
        )
        self.assertFalse(r_bypass["ok"])
        self.assertEqual(r_bypass.get("code"), "CROSS_VERIFY_MISMATCH_UNRESOLVED")
        self.assertEqual(meta_bypass["spec_status"], "SPEC_FAIL")
        r_ren_blk, _, _ = app._execute_tool("render_schematic", {}, reloaded)
        self.assertFalse(r_ren_blk["ok"])

        # 3b) Passing cross_verify=True with a WEAKER/DIFFERENT stimulus (cycles=6) MUST NOT clear cycles=16 mismatch!
        with patch.object(
            vcs,
            "run_external_verilog_cross_verify",
            return_value={"status": "verified_match", "available": True, "supported": True, "backend": "iverilog", "matches_builtin": True, "glitch_count": 0},
        ):
            r_weak, _, _ = app._execute_tool(
                "simulate_netlist",
                {"cycles": 6, "reset_cycles": 1, "assertions": [{"type": "period", "expected": 5}], "cross_verify": True},
                reloaded,
            )
        self.assertFalse(r_weak["ok"])
        self.assertEqual(r_weak.get("code"), "CROSS_VERIFY_MISMATCH_UNRESOLVED")

        # 4) Re-verifying the SAME stimulus with verified_match clears the block cleanly!
        with patch.object(
            vcs,
            "run_external_verilog_cross_verify",
            return_value={"status": "verified_match", "available": True, "supported": True, "backend": "iverilog", "matches_builtin": True, "glitch_count": 0},
        ):
            r_ok_again, _, meta_ok_again = app._execute_tool(
                "simulate_netlist",
                {"cycles": 16, "reset_cycles": 1, "assertions": [{"type": "period", "expected": 5}], "cross_verify": True},
                reloaded,
            )
        self.assertTrue(r_ok_again["ok"], r_ok_again)
        self.assertEqual(meta_ok_again["spec_status"], "SPEC_PASS")
        r_ren_ok, _, _ = app._execute_tool("render_schematic", {}, reloaded)
        self.assertTrue(r_ren_ok["ok"], r_ren_ok)

        # 5) Auto cross_verify on freq_div when omitted (and honest unverified when no backend), opt-in for non-freq_div!
        sid_auto = "ut_r242_autocv_" + uuid.uuid4().hex[:6]
        sess_auto = app._get_session(sid_auto)
        self.addCleanup(app._delete_session, sid_auto)
        with patch.object(
            vcs,
            "run_external_verilog_cross_verify",
            return_value={"status": "unverified", "available": False, "supported": True, "backend": None, "reason": "no_backend_installed"},
        ) as m_cv:
            # Non-freq_div without cross_verify -> does NOT auto-call cross_verify!
            r_no_fd, _, _ = app._execute_tool(
                "simulate_netlist",
                {"netlist": nl_u, "cycles": 16, "reset_cycles": 1, "assertions": [{"type": "period", "expected": 5}]},
                sess_auto,
            )
            self.assertTrue(r_no_fd["ok"], r_no_fd)
            self.assertEqual(m_cv.call_count, 0)

            # freq_div without cross_verify -> auto-triggers cross_verify and reports unverified honestly!
            r_fd_auto, _, _ = app._execute_tool(
                "simulate_netlist",
                {"cycles": 16, "reset_cycles": 1, "assertions": [{"type": "freq_div", "output": "Y", "divisor": 2.5}]},
                sess_auto,
            )
            self.assertTrue(r_fd_auto["ok"], r_fd_auto)
            self.assertEqual(m_cv.call_count, 1)
            self.assertEqual(r_fd_auto["cross_verify"]["status"], "unverified")
            self.assertTrue(r_fd_auto["cross_verify"].get("auto_triggered"))
            self.assertIn("未验证", app._build_deterministic_delivery_fact_card(sess_auto))

        # 6) import_structural_verilog parity: replay key & history folding!
        k_wr, *_ = app._canonical_tool_replay_key("import_structural_verilog", {"verilog": "input A; output Y;"}, sess_auto)
        k_dr, *_ = app._canonical_tool_replay_key("import_structural_verilog", {"verilog": "input A; output Y;", "dry_run": True}, sess_auto)
        self.assertEqual(k_wr, "write")
        self.assertEqual(k_dr, "readonly")
        big_v = "input CLK;\n" + ("// comment line padding\n" * 60)
        hist_v = [
            {"role": "user", "content": "导入电路"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "v1", "type": "function", "function": {"name": "import_structural_verilog", "arguments": json.dumps({"verilog": big_v})}}]},
            {"role": "tool", "tool_call_id": "v1", "name": "import_structural_verilog", "content": json.dumps({"ok": True, "netlist_rev": 1, "components_count": 2, "nets_count": 4, "erc": {"ok": True}})},
            {"role": "assistant", "content": "后续1"},
            {"role": "assistant", "content": "后续2"},
        ]
        folded_v = app._fold_old_tool_history(hist_v, explicit_cutoff_idx=3)
        self.assertIn("_folded", folded_v[1]["tool_calls"][0]["function"]["arguments"])

    def test_r24_2_lightweight_empty_thinking_recovery_and_prompt_guidance(self):
        # 1) Productive EMPTY lookup_chip + normal patch_netlist -> streak stays 0, 0 nudges, 0 deep borrows!
        sid_ok = "ut_r242_emp_ok_" + uuid.uuid4().hex[:6]
        sess_ok = app._get_session(sid_ok)
        self.addCleanup(app._delete_session, sid_ok)
        mk_sse = TestRound12RuntimeControls._make_sse_response
        ok_replies = [
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "lk1", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC74"]}'}}]),
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "p1", "function": {"name": "patch_netlist", "arguments": json.dumps({"title": "T1", "add_components": [{"id": "U1A", "chip": "74HC74", "unit": "A"}], "auto_sim": False})}}]),
            mk_sse(content="已完成初步器件放置，是否继续连线？", reasoning="", reasoning_tokens=1),
        ]
        run_ok, _ = TestRound12RuntimeControls._run_worker(self, sess=sess_ok, user_message="查74HC74并放一个触发器", replies=ok_replies)
        self.assertEqual(run_ok["status"], "completed")
        self.assertEqual(sess_ok["agent_health"]["actionable_empty_think_streak"], 0)
        self.assertEqual(sess_ok["agent_health"]["empty_think_recovery_nudges"], 0)
        self.assertEqual(sess_ok["agent_health"]["empty_think_deep_borrows"], 0)

        # 2) Consecutive unproductive EMPTY write errors in auto -> R28 synchronized Tier 1 factual nudge (no "输出思维链")
        #    + Tier 2 single-round api_effort="high" wake-up pulse (4096 cap, drops right back to "low" next round), ZERO forced compaction!
        sid_st = "ut_r242_emp_st_" + uuid.uuid4().hex[:6]
        sess_st = app._get_session(sid_st)
        self.addCleanup(app._delete_session, sid_st)
        st_replies = [
            mk_sse(
                reasoning="",
                reasoning_tokens=1,
                tool_calls=[{"index": 0, "id": f"bad{i}", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": [f"Missing{i}.Q"]}]})}}],
            )
            for i in range(11)
        ] + [mk_sse(content="检测到多处器件未放置，请确认下一步。", reasoning="", reasoning_tokens=1)]
        run_st, bodies_st = TestRound12RuntimeControls._run_worker(self, sess=sess_st, user_message="继续接线", replies=st_replies, reasoning_effort="auto")
        self.assertEqual(run_st["status"], "completed")
        tel_st = sess_st["round_telemetry"]
        nudge_rounds = [i for i, t in enumerate(tel_st) if t.get("nudge_kind") == "empty_stalled"]
        borrow_rounds = [i for i, t in enumerate(tel_st) if t.get("empty_think_deep_borrow")]
        self.assertEqual(nudge_rounds, [3, 6, 9], tel_st)
        self.assertEqual(borrow_rounds, [3, 4, 6, 7, 9, 10], tel_st)
        self.assertEqual(sess_st["agent_health"]["empty_think_deep_borrows"], 6)
        for bi in borrow_rounds:
            self.assertEqual(tel_st[bi]["stage"], "deep")
            self.assertEqual(tel_st[bi]["reasoning_budget_tokens"], 2048)
            self.assertEqual(tel_st[bi]["api_effort"], "high")
        # Between 2-round windows, effort drops back to "low" (rounds 5 and 8)
        self.assertEqual(tel_st[5]["api_effort"], "low")
        self.assertEqual(tel_st[8]["api_effort"], "low")
        # Verify Tier 1 factual nudge mentions rev & error and NEVER tells the model to output chain-of-thought!
        nudge_msg = bodies_st[nudge_rounds[0]]["messages"][-1]["content"]
        self.assertIn("事实纠偏", nudge_msg)
        self.assertIn("rev 0", nudge_msg)
        self.assertNotIn("思维链", nudge_msg)
        # Verify ZERO forced compaction!
        self.assertFalse(any(t.get("compacted") for t in tel_st))

        # 2b) Once a single-round api_effort="high" wake-up pulse restores HEALTHY thinking, streak resets & effort drops to "low"
        sid_wake = "ut_r28_emp_wake_" + uuid.uuid4().hex[:6]
        sess_wake = app._get_session(sid_wake)
        self.addCleanup(app._delete_session, sid_wake)
        wake_replies = [
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": f"wbad{i}", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": [f"MissingW{i}.Q"]}]})}}])
            for i in range(3)
        ] + [
            mk_sse(
                reasoning="先检查网表，尚未添加器件，现在先放置触发器 U1A 再连线。",
                reasoning_tokens=48,
                tool_calls=[{"index": 0, "id": "wok1", "function": {"name": "patch_netlist", "arguments": json.dumps({"title": "W1", "add_components": [{"id": "U1A", "chip": "74HC74", "unit": "A"}], "auto_sim": False})}}],
            ),
            mk_sse(content="已按分析放置器件，是否继续？", reasoning="已完成初步放置，等待确认。", reasoning_tokens=20),
        ]
        run_wake, _ = TestRound12RuntimeControls._run_worker(self, sess=sess_wake, user_message="继续接线", replies=wake_replies, reasoning_effort="auto")
        self.assertEqual(run_wake["status"], "completed")
        tel_wake = sess_wake["round_telemetry"]
        self.assertEqual(tel_wake[3]["api_effort"], "high")
        self.assertTrue(tel_wake[3]["empty_think_deep_borrow"])
        self.assertEqual(tel_wake[3]["actionable_empty_think_streak"], 0)
        # Round 4 is the 2nd round of the 2-round recovery window (allows patch + verify under high, then closes on stop)
        self.assertEqual(tel_wake[4]["api_effort"], "high")
        self.assertEqual(sess_wake["agent_health"]["empty_think_deep_borrows"], 2)

        # 3) Manual reasoning_effort="low" MUST NOT be altered by empty-think recovery!
        sid_man = "ut_r242_emp_man_" + uuid.uuid4().hex[:6]
        sess_man = app._get_session(sid_man)
        self.addCleanup(app._delete_session, sid_man)
        man_replies = [
            mk_sse(
                reasoning="",
                reasoning_tokens=1,
                tool_calls=[{"index": 0, "id": f"mbad{i}", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": [f"MissingM{i}.Q"]}]})}}],
            )
            for i in range(6)
        ] + [mk_sse(content="请确认。", reasoning="", reasoning_tokens=1)]
        run_man, _ = TestRound12RuntimeControls._run_worker(self, sess=sess_man, user_message="继续", replies=man_replies, reasoning_effort="low")
        self.assertEqual(run_man["status"], "completed")
        self.assertEqual(sess_man["agent_health"]["empty_think_recovery_nudges"], 0)
        self.assertEqual(sess_man["agent_health"]["empty_think_deep_borrows"], 0)

        # 4) System prompt contains refined general fractional p/q & async cascade direction methodology (no lab answers!)
        sp = prompts.get_system_prompt()
        self.assertIn("半拍边沿表", sp)
        self.assertIn("寄存化后合并", sp)
        self.assertIn("1→0", sp)
        self.assertIn("0→1", sp)

    def test_r24_2_gpt_review_p0_p1_p2_counterexamples(self):
        import logic_verifier as lv
        import structural_verilog as sv
        import verilog_cross_sim as vcs

        # P1-01: Exact Fraction duty comparison — 1/3 vs 0.3333±0 MUST FAIL, 2/5 (0.4) vs 0.35±0.05 MUST PASS!
        sim_13 = {"mode": "sequential", "cycle_info": {}, "half_cycle_sequences": {"Y": "100" * 6}}
        r_13 = lv.evaluate_spec_assertions(sim_13, [{"type": "freq_div", "output": "Y", "divisor": 1.5, "duty_cycle": 0.3333, "duty_tolerance": 0}])
        self.assertEqual(r_13["status"], "SPEC_FAIL", r_13)

        sim_25 = {"mode": "sequential", "cycle_info": {}, "half_cycle_sequences": {"Y": "11000" * 4}}
        r_25 = lv.evaluate_spec_assertions(sim_25, [{"type": "freq_div", "output": "Y", "divisor": 2.5, "duty_cycle": 0.35, "duty_tolerance": 0.05}])
        self.assertEqual(r_25["status"], "SPEC_PASS", r_25)

        # P2-01 + P2-02: Strict runtime param validation (min_periods="oops", require_uniform_edges=0) & divisor=1e308 no OverflowError!
        self.assertEqual(
            lv.evaluate_spec_assertions(sim_25, [{"type": "freq_div", "output": "Y", "divisor": 2.5, "min_periods": "oops"}])["status"],
            "SPEC_FAIL",
        )
        self.assertEqual(
            lv.evaluate_spec_assertions(sim_25, [{"type": "freq_div", "output": "Y", "divisor": 2.5, "require_uniform_edges": 0}])["status"],
            "SPEC_FAIL",
        )
        nl_u = self._build_uniform_2p5_divider()
        pre_huge = lv.precheck_spec_assertions(nl_u, [{"type": "freq_div", "output": "Y", "divisor": 1e308}])
        self.assertFalse(pre_huge["ok"])
        self.assertEqual(lv.evaluate_spec_assertions(sim_25, [{"type": "freq_div", "output": "Y", "divisor": 1e308}])["status"], "SPEC_FAIL")

        # P1-03: Extra/out-of-range HC sample (e.g. HC 2 0 X when expected_half_cycles=2) MUST return unverified!
        p_extra = vcs.parse_verilog_sim_output("HC 0 0 0\nHC 1 1 1\nHC 2 0 X\n", ["Y"], builtin_half_cycle_sequences={"Y": "01"}, expected_half_cycles=2)
        self.assertEqual(p_extra["status"], "unverified", p_extra)
        self.assertFalse(p_extra["matches_builtin"])
        self.assertEqual(p_extra.get("extra_half_cycles"), [2])

        # P1-02 + R29: Fresh non-sim readonly/lookup FREEZES actionable_empty_think_streak (neither triggers alone nor
        # wipes prior consecutive failures!), so 2 fails + 2 fresh lookups do NOT trigger yet, while the 3rd fail DOES!
        sid_ro = "ut_r242_ro_brk_" + uuid.uuid4().hex[:6]
        sess_ro = app._get_session(sid_ro)
        self.addCleanup(app._delete_session, sid_ro)
        mk_sse = TestRound12RuntimeControls._make_sse_response
        ro_replies = [
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "b1", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": ["M1.Q"]}]})}}]),
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "b2", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": ["M2.Q"]}]})}}]),
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "lk1", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC00"]}'}}]),
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "lk2", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC04"]}'}}]),  # fresh readonly freezes streak at 2!
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "b3", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": ["M3.Q"]}]})}}]),  # 3rd fail hits streak=3 -> wakes R5!
            mk_sse(reasoning="已根据唤醒检查缺失器件。", reasoning_tokens=40, content="已核对，是否继续？"),
        ]
        run_ro, _ = TestRound12RuntimeControls._run_worker(self, sess=sess_ro, user_message="继续", replies=ro_replies, reasoning_effort="auto")
        self.assertEqual(run_ro["status"], "completed")
        tel_ro = sess_ro["round_telemetry"]
        # Rounds 2 & 3 (fresh lookups) froze streak at 2 without firing early; Round 4 (3rd fail) hit streak=3 -> woke Round 5!
        self.assertEqual([t["actionable_empty_think_streak"] for t in tel_ro[:5]], [1, 2, 2, 2, 3], tel_ro)
        self.assertFalse(tel_ro[3]["empty_think_deep_borrow"])
        self.assertFalse(tel_ro[4]["empty_think_deep_borrow"])
        self.assertTrue(tel_ro[5]["empty_think_deep_borrow"])
        self.assertEqual(tel_ro[5]["api_effort"], "high")
        self.assertEqual(sess_ro["agent_health"]["empty_think_recovery_nudges"], 1)
        self.assertEqual(sess_ro["agent_health"]["empty_think_deep_borrows"], 1)

        sid_ro_dup = "ut_r28_ro_dup_" + uuid.uuid4().hex[:6]
        sess_ro_dup = app._get_session(sid_ro_dup)
        self.addCleanup(app._delete_session, sid_ro_dup)
        ro_dup_replies = [
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "db1", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": ["M1.Q"]}]})}}]),
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "db2", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": ["M2.Q"]}]})}}]),
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "dlk1", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC00"]}'}}]),
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "dlk2", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC00"]}'}}]),  # DUPLICATE_READ hits streak=3 -> wakes R4!
            mk_sse(content="已根据唤醒提醒完成核对，请问是否继续？", reasoning="分析错误原因后确认器件缺失。", reasoning_tokens=30),
        ]
        run_ro_dup, _ = TestRound12RuntimeControls._run_worker(self, sess=sess_ro_dup, user_message="继续", replies=ro_dup_replies, reasoning_effort="auto")
        self.assertEqual(run_ro_dup["status"], "completed")
        # R3 DUPLICATE_READ hits streak=3 (with tool_replay nudge already active, so empty_stalled nudge stays non-overlapping)
        # and immediately triggers the R4 api_effort="high" wake-up!
        self.assertEqual(sess_ro_dup["agent_health"]["empty_think_deep_borrows"], 1)
        self.assertEqual(sess_ro_dup["round_telemetry"][4]["api_effort"], "high")
        self.assertTrue(sess_ro_dup["round_telemetry"][4]["empty_think_deep_borrow"])

        # P2-03: Long alias chain resolves in O(N) (<0.2s for 800 aliases) and rejects >2048 aliases!
        chain_lines = ["input A; output Y; wire " + ", ".join(f"w{i}" for i in range(800)) + ";", "IC_74HC04 U1A (.A(A), .Y(w0));"]
        chain_lines += [f"assign w{i} = w{i - 1};" for i in range(1, 800)]
        chain_lines.append("assign Y = w799;")
        t0 = time.monotonic()
        nl_ch = sv.parse_structural_verilog("\n".join(chain_lines))
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(len(nl_ch["components"]), 1)

    def test_r24_3_residual_counterexamples_exact_bounds_and_malformed_hc(self):
        import logic_verifier as lv
        import verilog_cross_sim as vcs

        # 1) P1-03 residual: negative / malformed HC and GLITCH lines MUST return unverified (NEVER verified_match!)
        for bad_line in ("HC -1 1 0\n", "HC 2 2 1\n", "HC foo bar baz\n", "GLITCH bad line\n", "GLITCH 9 100 10 0 1 0\n"):
            p_bad = vcs.parse_verilog_sim_output(
                "HC 0 0 0\nHC 1 1 1\n" + bad_line,
                ["Y"],
                builtin_half_cycle_sequences={"Y": "01"},
                expected_half_cycles=2,
            )
            self.assertEqual(p_bad["status"], "unverified", (bad_line, p_bad))
            self.assertFalse(p_bad["matches_builtin"], (bad_line, p_bad))
            self.assertTrue(bool(p_bad.get("phase_errors")), (bad_line, p_bad))

        # 2) P2-02 residual: Giant Python ints (10**400) MUST NOT raise OverflowError in precheck or runtime!
        nl_u = self._build_uniform_2p5_divider()
        sim_25 = {"mode": "sequential", "cycle_info": {}, "half_cycle_sequences": {"Y": "11000" * 4}}
        for bad_a in (
            {"type": "freq_div", "output": "Y", "divisor": 10**400},
            {"type": "freq_div", "output": "Y", "divisor": 2.5, "duty_cycle": 10**400},
            {"type": "freq_div", "output": "Y", "divisor": 2.5, "duty_cycle": 0.4, "duty_tolerance": 10**400},
            {"type": "freq_div", "output": "Y", "divisor": 2.5, "min_periods": 1000},
        ):
            pre_r = lv.precheck_spec_assertions(nl_u, [bad_a])
            self.assertFalse(pre_r["ok"], (bad_a, pre_r))
            ev_r = lv.evaluate_spec_assertions(sim_25, [bad_a])
            self.assertEqual(ev_r["status"], "SPEC_FAIL", (bad_a, ev_r))

        # 3) P2-01 residual: Near half-integer 2.5000001 MUST be rejected strictly (zero float tolerance!)
        pre_approx = lv.precheck_spec_assertions(nl_u, [{"type": "freq_div", "output": "Y", "divisor": 2.5000001}])
        self.assertFalse(pre_approx["ok"], pre_approx)
        ev_approx = lv.evaluate_spec_assertions(sim_25, [{"type": "freq_div", "output": "Y", "divisor": 2.5000001}])
        self.assertEqual(ev_approx["status"], "SPEC_FAIL", ev_approx)

        # 4) Steady-state vs startup-transient distinction clearly reported
        sim_tr = {"mode": "sequential", "cycle_info": {}, "half_cycle_sequences": {"Y": "00010111" + "11000" * 6}}
        ev_tr = lv.evaluate_spec_assertions(sim_tr, [{"type": "freq_div", "output": "Y", "divisor": 2.5}])
        self.assertEqual(ev_tr["status"], "SPEC_PASS", ev_tr)
        self.assertTrue(ev_tr["results"][0]["steady_state_only"])
        self.assertEqual(ev_tr["results"][0]["startup_transient_half_cycles"], 8)

    def test_r24_3_output_vector_sequence_and_three_state_contradiction_gate(self):
        import logic_verifier as lv
        import simulator as sim_mod

        # 1) Synchronized output_vector_sequence: allows joint cyclic rotation, REJECTS reversed/independent per-bit rotation!
        nl_lamps = {
            "title": "4-lamp",
            "components": [{"id": f"D{i}", "chip": "LED"} for i in range(4)],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": f"L{i}", "net": f"L{i}"} for i in range(4)],
            "nets": [{"name": f"L{i}", "nodes": [f"D{i}.A"]} for i in range(4)],
        }
        pre_ok = lv.precheck_spec_assertions(nl_lamps, [{
            "type": "output_vector_sequence",
            "outputs": ["L0", "L1", "L2", "L3"],
            "expected": ["0111", "1011", "1101", "1110"],
            "cycle": True,
        }])
        self.assertTrue(pre_ok["ok"], pre_ok)
        pre_bad = lv.precheck_spec_assertions(nl_lamps, [{
            "type": "output_vector_sequence",
            "outputs": ["L0", "L0"],
            "expected": ["01", "10"],
        }])
        self.assertFalse(pre_bad["ok"])

        # Right-shift (rotated phase start: 1011 -> 1101 -> 1110 -> 0111) MUST PASS
        sim_right = {
            "mode": "sequential",
            "ok": True,
            "erc": {"ok": True, "errors": [], "warnings": []},
            "cycle_info": {},
            "sequences": {"L0": "1110" * 3, "L1": "0111" * 3, "L2": "1011" * 3, "L3": "1101" * 3},
            "event_diagnostics": {
                "shift_pattern_checks": [{
                    "group": "L",
                    "outputs_in_order": ["L0", "L1", "L2", "L3"],
                    "pattern_kind": "single_low",
                    "observed_shift_direction": "increasing_index_right",
                    "positions_sample": [1, 2, 3, 0, 1, 2, 3, 0],
                }]
            },
        }
        ev_r = lv.evaluate_spec_assertions(sim_right, [{
            "type": "output_vector_sequence",
            "outputs": ["L0", "L1", "L2", "L3"],
            "expected": ["0111", "1011", "1101", "1110"],
            "cycle": True,
        }])
        self.assertEqual(ev_r["status"], "SPEC_PASS", ev_r)

        # Left-shift (1110 -> 1101 -> 1011 -> 0111): every single output STILL has '1110' rotated,
        # yet synchronized output_vector_sequence MUST FAIL!
        sim_left = {
            "mode": "sequential",
            "ok": True,
            "erc": {"ok": True, "errors": [], "warnings": []},
            "cycle_info": {},
            "sequences": {"L0": "1110" * 3, "L1": "1101" * 3, "L2": "1011" * 3, "L3": "0111" * 3},
            "event_diagnostics": {
                "shift_pattern_checks": [{
                    "group": "L",
                    "outputs_in_order": ["L0", "L1", "L2", "L3"],
                    "pattern_kind": "single_low",
                    "observed_shift_direction": "decreasing_index_left",
                    "positions_sample": [3, 2, 1, 0, 3, 2, 1, 0],
                }]
            },
        }
        ev_l = lv.evaluate_spec_assertions(sim_left, [{
            "type": "output_vector_sequence",
            "outputs": ["L0", "L1", "L2", "L3"],
            "expected": ["0111", "1011", "1101", "1110"],
            "cycle": True,
        }])
        self.assertEqual(ev_l["status"], "SPEC_FAIL", ev_l)

        # 2) Three-state requirement evaluation: VERIFIED on right-shift with output_vector_sequence;
        #    CONTRADICTED on left-shift even if weak individual assertions passed!
        sid_sh = "ut_r243_sh_" + uuid.uuid4().hex[:6]
        sess_sh = app._get_session(sid_sh)
        self.addCleanup(app._delete_session, sid_sh)
        app._sync_task_checklist(sess_sh, "用74HC74设计流水灯，灯有四个，始终3亮1暗，右移")
        efp_l = app._canonical_netlist_fp(nl_lamps)
        sess_sh["netlist_rev"] = 1
        sess_sh["validated_rev"] = 1
        sess_sh["spec_validated_rev"] = 1
        sess_sh["netlist_key"] = app._netlist_key(nl_lamps)
        sess_sh["draft_netlist"] = nl_lamps
        sess_sh["last_sim"] = sim_left
        sess_sh["verified_assertions_by_fp"] = {
            efp_l: [{"assertion": {"type": "output_sequence", "output": "L0", "expected": "1110"}, "result": {}, "run_epoch": 1}]
        }
        st_left = app._evaluate_requirement_states(sess_sh, nl_lamps, sim_left)
        self.assertTrue(any(c["code"] == "SHIFT_DIRECTION_CONTRADICTION" for c in st_left["contradicted"]), st_left)
        fc_left = app._build_deterministic_delivery_fact_card(sess_sh)
        self.assertIn("任务验收状态", fc_left)
        self.assertIn("与题目要求直接矛盾", fc_left)

        # Passing output_vector_sequence on sim_right certifies lamp_count, lamp_pattern, and shift_dir!
        sess_sh["last_sim"] = sim_right
        sess_sh["verified_assertions_by_fp"] = {
            efp_l: [{
                "assertion": {
                    "type": "output_vector_sequence",
                    "outputs": ["L0", "L1", "L2", "L3"],
                    "expected": ["0111", "1011", "1101", "1110"],
                    "cycle": True,
                },
                "result": ev_r["results"][0],
                "run_epoch": 1,
            }]
        }
        st_right = app._evaluate_requirement_states(sess_sh, nl_lamps, sim_right)
        self.assertEqual(st_right["contradicted"], [])
        self.assertIn("4 路/盏灯", st_right["verified"])
        self.assertIn("3 亮 1 暗", st_right["verified"])
        self.assertIn("移位方向（右移）", st_right["verified"])

        # 3) Real simulate_netlist + render_schematic hard gate on broken RS debounce latch & down-counting 74HC74!
        sid_db = "ut_r243_db_" + uuid.uuid4().hex[:6]
        sess_db = app._get_session(sid_db)
        self.addCleanup(app._delete_session, sid_db)
        app._sync_task_checklist(sess_db, "1. 用与非门构成基本RS触发器消抖动开关。2. 用74HC74构成两位异步二进制加法计数器，实现4分频。")
        nl_bad_exp5 = {
            "title": "bad_exp5",
            "components": [
                {"id": "U1A", "chip": "74HC00", "unit": "A"},
                {"id": "U1B", "chip": "74HC00", "unit": "B"},
                {"id": "U2A", "chip": "74HC74", "unit": "A"},
                {"id": "U2B", "chip": "74HC74", "unit": "B"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
                {"name": "KEY", "kind": "signal", "default": 1},
            ],
            "outputs": [
                {"name": "DB_Q", "net": "DB_Q"},
                {"name": "Q0", "net": "Q0"},
                {"name": "Q1", "net": "Q1"},
            ],
            "nets": [
                # Broken RS latch: U1B.A tied to VCC!
                {"name": "KEY", "nodes": ["KEY", "U1A.A"]},
                {"name": "DB_Q", "nodes": ["U1A.Y", "U1B.B"]},
                {"name": "DB_QN", "nodes": ["U1B.Y", "U1A.B"]},
                # Broken async UP counter: U2B.CLK driven by U2A.Q (counts DOWN instead of UP!)
                {"name": "CLK", "nodes": ["CLK", "U2A.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U2A.CLR_N", "U2B.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1B.A", "U2A.PRE_N", "U2B.PRE_N"]},
                {"name": "Q0", "nodes": ["U2A.Q", "U2B.CLK"]},
                {"name": "Q0_N", "nodes": ["U2A.Q_N", "U2A.D"]},
                {"name": "Q1", "nodes": ["U2B.Q"]},
                {"name": "Q1_N", "nodes": ["U2B.Q_N", "U2B.D"]},
            ],
        }
        r_bad, _, meta_bad = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_bad_exp5, "cycles": 16, "reset_cycles": 1, "assertions": [{"type": "freq_div", "output": "Q1", "divisor": 4}]},
            sess_db,
        )
        self.assertFalse(r_bad["ok"], r_bad)
        self.assertEqual(r_bad.get("code"), "REQUIREMENT_CONTRADICTED", r_bad)
        c_codes = {c["code"] for c in (r_bad.get("requirement_contradictions") or [])}
        self.assertIn("DEBOUNCE_LATCH_CONTRADICTION", c_codes)
        # R27 P0-06: Counter contradiction is scoped strictly to sub_2 (no cross-subtask leakage into sub_1!)
        st_sub2 = app._evaluate_requirement_states(sess_db, nl_bad_exp5, sess_db["last_sim"], explicit_subtask_id="sub_2")
        self.assertIn("COUNTER_DIRECTION_CONTRADICTION", {c["code"] for c in st_sub2["contradicted"]})
        self.assertEqual(sess_db["validated_rev"], -1)
        r_ren_blk, _, _ = app._execute_tool("render_schematic", {}, sess_db)
        self.assertFalse(r_ren_blk["ok"])

        # Anti-false-positive: when a healthy independent RS latch ALSO exists, auxiliary tied latch MUST NOT trigger contradiction!
        nl_aux = copy.deepcopy(nl_bad_exp5)
        nl_aux["components"].extend([
            {"id": "U1C", "chip": "74HC00", "unit": "C"},
            {"id": "U1D", "chip": "74HC00", "unit": "D"},
        ])
        nl_aux["inputs"].extend([
            {"name": "S_N", "kind": "signal", "default": 1},
            {"name": "R_N", "kind": "signal", "default": 1},
        ])
        nl_aux["nets"].extend([
            {"name": "S_N", "nodes": ["S_N", "U1C.A"]},
            {"name": "R_N", "nodes": ["R_N", "U1D.A"]},
            {"name": "OK_Q", "nodes": ["U1C.Y", "U1D.B"]},
            {"name": "OK_QN", "nodes": ["U1D.Y", "U1C.B"]},
        ])
        sim_aux = sim_mod.simulate_netlist(nl_aux, cycles=12, reset_cycles=1)
        sid_aux = "ut_r243_aux_" + uuid.uuid4().hex[:6]
        sess_aux = app._get_session(sid_aux)
        self.addCleanup(app._delete_session, sid_aux)
        app._sync_task_checklist(sess_aux, "用与非门构成基本RS触发器消抖动开关")
        st_aux = app._evaluate_requirement_states(sess_aux, nl_aux, sim_aux)
        self.assertEqual(st_aux["contradicted"], [], st_aux)

    def test_r24_3_auto_cv_timing_timing_plan_force_refresh_empty_reset_and_readonly_nudge(self):
        import verilog_cross_sim as vcs

        # 1) P1: Auto cross_verify for freq_div MUST NOT trigger on builtin SPEC_FAIL / floating output Z!
        sid_cv = "ut_r243_cv_" + uuid.uuid4().hex[:6]
        sess_cv = app._get_session(sid_cv)
        self.addCleanup(app._delete_session, sid_cv)
        app._sync_task_checklist(sess_cv, "用74HC161实现2.5分频")
        nl_float = {
            "title": "float_y",
            "components": [{"id": "U1", "chip": "74HC161"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
            ],
        }
        with patch.object(vcs, "run_external_verilog_cross_verify", side_effect=AssertionError("auto cross_verify must NOT run on builtin SPEC_FAIL!")):
            r_fl, _, _ = app._execute_tool(
                "simulate_netlist",
                {"netlist": nl_float, "cycles": 16, "reset_cycles": 1, "assertions": [{"type": "freq_div", "output": "Y", "divisor": 2.5}]},
                sess_cv,
            )
        self.assertFalse(r_fl["ok"])
        self.assertNotEqual(r_fl.get("code"), "CROSS_VERIFY_MISMATCH")
        self.assertEqual((r_fl.get("spec_check") or {}).get("status"), "SPEC_FAIL")

        # Explicit cross_verify=True on builtin SPEC_FAIL runs side-by-side WITHOUT hiding builtin failure!
        with patch.object(
            vcs,
            "run_external_verilog_cross_verify",
            return_value={"status": "mismatch", "available": True, "supported": True, "backend": "iverilog", "matches_builtin": False, "mismatches": [{"output": "Y"}]},
        ):
            r_exp_cv, _, _ = app._execute_tool(
                "simulate_netlist",
                {"cycles": 16, "reset_cycles": 1, "assertions": [{"type": "freq_div", "output": "Y", "divisor": 2.5}], "cross_verify": True},
                sess_cv,
            )
        self.assertFalse(r_exp_cv["ok"])
        self.assertNotEqual(r_exp_cv.get("code"), "CROSS_VERIFY_MISMATCH")
        self.assertTrue(r_exp_cv.get("cross_verify_mismatch"))
        self.assertTrue(bool(sess_cv.get("cross_verify_mismatches")))

        # 2) P1: verify_logic(mode='timing_plan') + netlist_linkage
        r_tp, _, _ = app._execute_tool("verify_logic", {"mode": "timing_plan", "divisor": 2.5}, sess_cv)
        self.assertTrue(r_tp["ok"], r_tp)
        self.assertEqual(r_tp["half_cycles_per_period"], 5)
        self.assertFalse(r_tp["single_edge_sufficient"])
        self.assertIn("netlist_linkage", r_tp)

        # 3) P1: Repeated identical force_refresh=True on verify_logic MUST be intercepted on 2nd unchanged refresh!
        sid_fr = "ut_r243_fr_" + uuid.uuid4().hex[:6]
        sess_fr = app._get_session(sid_fr)
        self.addCleanup(app._delete_session, sid_fr)
        mk_sse = TestRound12RuntimeControls._make_sse_response
        vl_arg_plain = json.dumps({"mode": "derive_predicate", "bus": ["Q3", "Q2", "Q1", "Q0"], "expected": {"op": "eq", "value": 5}, "active_level": 0})
        vl_arg_refresh = json.dumps({"mode": "derive_predicate", "bus": ["Q3", "Q2", "Q1", "Q0"], "expected": {"op": "eq", "value": 5}, "active_level": 0, "force_refresh": True})
        fr_replies = [
            mk_sse(reasoning="Derive eq 5.", reasoning_tokens=30, tool_calls=[{"index": 0, "id": "f1", "function": {"name": "verify_logic", "arguments": vl_arg_plain}}]),
            mk_sse(reasoning="First force_refresh.", reasoning_tokens=30, tool_calls=[{"index": 0, "id": "f2", "function": {"name": "verify_logic", "arguments": vl_arg_refresh}}]),
            mk_sse(reasoning="Second force_refresh MUST short-circuit.", reasoning_tokens=30, tool_calls=[{"index": 0, "id": "f3", "function": {"name": "verify_logic", "arguments": vl_arg_refresh}}]),
            mk_sse(content="已确认推导结果，请问是否继续搭建？", reasoning="Stop cleanly.", reasoning_tokens=20),
        ]
        run_fr, _ = TestRound12RuntimeControls._run_worker(self, sess=sess_fr, user_message="用74HC161实现2.5分频", replies=fr_replies, reasoning_effort="auto")
        self.assertEqual(run_fr["status"], "completed")
        tmsgs_fr = [json.loads(m["content"]) for m in sess_fr["messages"] if m.get("role") == "tool"]
        self.assertEqual(len(tmsgs_fr), 3)
        self.assertTrue(tmsgs_fr[1].get("unchanged_refresh"))
        self.assertIs(tmsgs_fr[1].get("new_evidence"), False)
        self.assertEqual(tmsgs_fr[2].get("code"), "DUPLICATE_READ", tmsgs_fr[2])
        self.assertIs(tmsgs_fr[2].get("new_evidence"), False)
        self.assertIn("pending_action", tmsgs_fr[2])

        # 4) P2: EMPTY write x2 -> no-tool round -> EMPTY write x2 MUST reset actionable_empty_think_streak on the no-tool round!
        sid_em = "ut_r243_em_" + uuid.uuid4().hex[:6]
        sess_em = app._get_session(sid_em)
        self.addCleanup(app._delete_session, sid_em)
        em_replies = [
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "e1", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": ["M1.Q"]}]})}}]),
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "e2", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": ["M2.Q"]}]})}}]),
            mk_sse(content="接下来继续检查连线", reasoning="", reasoning_tokens=1),  # no-tool premature_stop -> MUST reset EMPTY streak!
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "e3", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": ["M3.Q"]}]})}}]),
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "e4", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": ["M4.Q"]}]})}}]),
            mk_sse(content="请确认是否继续？", reasoning="", reasoning_tokens=1),
        ]
        run_em, _ = TestRound12RuntimeControls._run_worker(self, sess=sess_em, user_message="继续", replies=em_replies, reasoning_effort="auto")
        self.assertEqual(run_em["status"], "completed")
        self.assertEqual(sess_em["agent_health"]["empty_think_recovery_nudges"], 0)
        self.assertEqual(sess_em["agent_health"]["empty_think_deep_borrows"], 0)

        # 5) P2: Empty-draft 4-round non-duplicate readonly nudge triggers for build tasks, NEVER for pure Q&A / analysis-only!
        def _run_4_readonly(prompt_txt: str):
            sid_q = "ut_r243_ro4_" + uuid.uuid4().hex[:6]
            sess_q = app._get_session(sid_q)
            self.addCleanup(app._delete_session, sid_q)
            ro4_replies = [
                mk_sse(reasoning="q1", reasoning_tokens=20, tool_calls=[{"index": 0, "id": "r1", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC00"]}'}}]),
                mk_sse(reasoning="q2", reasoning_tokens=20, tool_calls=[{"index": 0, "id": "r2", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC04"]}'}}]),
                mk_sse(reasoning="q3", reasoning_tokens=20, tool_calls=[{"index": 0, "id": "r3", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC74"]}'}}]),
                mk_sse(reasoning="q4", reasoning_tokens=20, tool_calls=[{"index": 0, "id": "r4", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC161"]}'}}]),
                mk_sse(content="已完成查询说明。", reasoning="done", reasoning_tokens=20),
            ]
            _, captured_bodies = TestRound12RuntimeControls._run_worker(self, sess=sess_q, user_message=prompt_txt, replies=ro4_replies, reasoning_effort="auto")
            return captured_bodies

        bodies_build = _run_4_readonly("用74HC161设计一个2.5分频电路并出图")
        r5_build_txt = json.dumps(bodies_build[4]["messages"], ensure_ascii=False)
        self.assertIn("草稿仍为空（rev 0）且已连续 4 轮仅执行只读查询/推导", r5_build_txt)

        bodies_qa = _run_4_readonly("解释一下 74HC00 和 74HC161 的引脚区别是什么？")
        r5_qa_txt = json.dumps(bodies_qa[4]["messages"], ensure_ascii=False)
        self.assertNotIn("草稿仍为空（rev 0）且已连续 4 轮仅执行只读查询/推导", r5_qa_txt)

    def test_r24_4_astra_3p0_6p1_3p2_closure(self):
        import logic_verifier as lv
        import simulator as sim_mod
        import verilog_cross_sim as vcs

        # --- P0-01: Persisted contradiction CANNOT be washed away by shortening cycles=2 + weak assertion + render! ---
        sid_p01 = "ut_r244_p01_" + uuid.uuid4().hex[:6]
        sess_p01 = app._get_session(sid_p01)
        self.addCleanup(app._delete_session, sid_p01)
        app._sync_task_checklist(sess_p01, "用74HC74双D触发器构成两位异步二进制加法计数器")
        nl_down = {
            "title": "down_cnt",
            "components": [
                {"id": "U2A", "chip": "74HC74", "unit": "A"},
                {"id": "U2B", "chip": "74HC74", "unit": "B"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
            ],
            "outputs": [{"name": "Q0", "net": "Q0"}, {"name": "Q1", "net": "Q1"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U2A.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U2A.CLR_N", "U2B.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U2A.PRE_N", "U2B.PRE_N"]},
                {"name": "Q0", "nodes": ["U2A.Q", "U2B.CLK"]},
                {"name": "Q0_N", "nodes": ["U2A.Q_N", "U2A.D"]},
                {"name": "Q1", "nodes": ["U2B.Q"]},
                {"name": "Q1_N", "nodes": ["U2B.Q_N", "U2B.D"]},
            ],
        }
        r16, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_down, "cycles": 16, "reset_cycles": 1, "assertions": [{"type": "output_sequence", "output": "Q0", "expected": "01"}]},
            sess_p01,
        )
        self.assertFalse(r16["ok"])
        self.assertEqual(r16.get("code"), "REQUIREMENT_CONTRADICTED")
        # Shortening to cycles=2 MUST STILL be blocked by persisted contradiction ledger!
        r2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"cycles": 2, "reset_cycles": 1, "assertions": [{"type": "output_sequence", "output": "Q0", "expected": "01"}]},
            sess_p01,
        )
        self.assertFalse(r2["ok"], r2)
        self.assertEqual(r2.get("code"), "REQUIREMENT_CONTRADICTED", r2)
        r_ren, _, _ = app._execute_tool("render_schematic", {}, sess_p01)
        self.assertFalse(r_ren["ok"], r_ren)

        # --- P0-02: Pure combinational RS latch (no 74HC74!) MUST trigger DEBOUNCE_LATCH_CONTRADICTION & block render! ---
        sid_p02 = "ut_r244_p02_" + uuid.uuid4().hex[:6]
        sess_p02 = app._get_session(sid_p02)
        self.addCleanup(app._delete_session, sid_p02)
        app._sync_task_checklist(sess_p02, "用与非门构成基本RS触发器消抖动开关")
        nl_pure_rs = {
            "title": "pure_bad_rs",
            "components": [
                {"id": "U1A", "chip": "74HC00", "unit": "A"},
                {"id": "U1B", "chip": "74HC00", "unit": "B"},
            ],
            "inputs": [{"name": "KEY", "kind": "signal", "default": 1}],
            "outputs": [{"name": "DB_Q", "net": "DB_Q"}],
            "nets": [
                {"name": "KEY", "nodes": ["KEY", "U1A.A"]},
                {"name": "VCC", "nodes": ["VCC", "U1B.A"]},
                {"name": "DB_Q", "nodes": ["U1A.Y", "U1B.B"]},
                {"name": "DB_QN", "nodes": ["U1B.Y", "U1A.B"]},
            ],
        }
        r_rs, _, _ = app._execute_tool("simulate_netlist", {"netlist": nl_pure_rs}, sess_p02)
        self.assertFalse(r_rs["ok"], r_rs)
        self.assertEqual(r_rs.get("code"), "REQUIREMENT_CONTRADICTED", r_rs)
        r_rs_ren, _, _ = app._execute_tool("render_schematic", {}, sess_p02)
        self.assertFalse(r_rs_ren["ok"], r_rs_ren)

        # --- P0-03: Reversing outputs ['L3','L2','L1','L0'] MUST NOT turn real left-shift into VERIFIED right-shift! ---
        nl_lamps = {
            "title": "lamps_p03",
            "components": [{"id": f"D{i}", "chip": "LED"} for i in range(4)],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": f"L{i}", "net": f"L{i}"} for i in range(4)],
            "nets": [{"name": f"L{i}", "nodes": [f"D{i}.A"]} for i in range(4)],
        }
        sim_left = {
            "mode": "sequential",
            "ok": True,
            "erc": {"ok": True, "errors": [], "warnings": []},
            "cycle_info": {},
            "sequences": {"L0": "1110" * 3, "L1": "1101" * 3, "L2": "1011" * 3, "L3": "0111" * 3},
            "event_diagnostics": {
                "shift_pattern_checks": [{
                    "group": "L",
                    "outputs_in_order": ["L0", "L1", "L2", "L3"],
                    "pattern_kind": "single_low",
                    "observed_shift_direction": "decreasing_index_left",
                    "positions_sample": [3, 2, 1, 0, 3, 2, 1, 0],
                }]
            },
        }
        sid_p03 = "ut_r244_p03_" + uuid.uuid4().hex[:6]
        sess_p03 = app._get_session(sid_p03)
        self.addCleanup(app._delete_session, sid_p03)
        app._sync_task_checklist(sess_p03, "设计4路流水灯，始终3亮1暗，右移")
        efp_p03 = app._canonical_netlist_fp(nl_lamps)
        sess_p03["netlist_rev"] = 1
        sess_p03["validated_rev"] = 1
        sess_p03["spec_validated_rev"] = 1
        sess_p03["netlist_key"] = app._netlist_key(nl_lamps)
        sess_p03["draft_netlist"] = nl_lamps
        sess_p03["last_sim"] = sim_left
        sess_p03["verified_assertions_by_fp"] = {
            efp_p03: [{
                "assertion": {
                    "type": "output_vector_sequence",
                    "outputs": ["L3", "L2", "L1", "L0"],
                    "expected": ["0111", "1011", "1101", "1110"],
                    "cycle": True,
                },
                "result": {"status": "PASS"},
                "run_epoch": 1,
            }]
        }
        st_p03 = app._evaluate_requirement_states(sess_p03, nl_lamps, sim_left)
        self.assertTrue(any(c["code"] == "SHIFT_DIRECTION_CONTRADICTION" for c in st_p03["contradicted"]), st_p03)
        self.assertNotIn("移位方向（右移）", st_p03["verified"])

        # --- P1-01: External outputs on Q_N counting UP MUST NOT be falsely contradicted! ---
        sid_qn = "ut_r244_qn_" + uuid.uuid4().hex[:6]
        sess_qn = app._get_session(sid_qn)
        self.addCleanup(app._delete_session, sid_qn)
        app._sync_task_checklist(sess_qn, "用74HC74双D触发器构成两位异步二进制加法计数器")
        nl_qn_up = copy.deepcopy(nl_down)
        nl_qn_up["outputs"] = [{"name": "Q0", "net": "Q0_N"}, {"name": "Q1", "net": "Q1_N"}]
        r_qn, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_qn_up,
                "cycles": 16,
                "reset_cycles": 1,
                "assertions": [{"type": "output_vector_sequence", "outputs": ["Q1", "Q0"], "expected": ["00", "01", "10", "11"]}],
            },
            sess_qn,
        )
        self.assertTrue(r_qn["ok"], r_qn)
        self.assertNotEqual(r_qn.get("code"), "REQUIREMENT_CONTRADICTED")

        # --- P1-02: Single transition 00->00->00->11 MUST NOT be flagged as sustained 'down'! ---
        cn_down = sim_mod._CompiledNetlist(nl_down)
        st_1tr = [
            {"regs": {"U2A": "0", "U2B": "0"}},
            {"regs": {"U2A": "0", "U2B": "0"}},
            {"regs": {"U2A": "0", "U2B": "0"}},
            {"regs": {"U2A": "1", "U2B": "1"}},
        ]
        cas_1tr = sim_mod._detect_async_cascade_directions(cn_down, st_1tr)
        self.assertTrue(cas_1tr)
        self.assertEqual(cas_1tr[0]["observed_direction"], "insufficient_transitions")

        # --- P1-04: Non-whitespace malformed HC:/GLITCH-1 & 4500-digit huge index MUST return unverified (no ValueError)! ---
        for bad_line in ("HC:-1\n", "GLITCH-1\n", f"HC {'9' * 4500} 0 0\n"):
            p_b = vcs.parse_verilog_sim_output(
                "HC 0 0 0\nHC 1 1 1\n" + bad_line,
                ["Y"],
                builtin_half_cycle_sequences={"Y": "01"},
                expected_half_cycles=2,
            )
            self.assertEqual(p_b["status"], "unverified", (bad_line[:20], p_b))
            self.assertFalse(p_b["matches_builtin"])

        # --- P1-05: timing_plan(3, duty_cycle=0.5) MUST report single_edge_sufficient=False & phase_shaping_required=True! ---
        tp3 = lv.analyze_timing_plan(3, duty_cycle=0.5)
        self.assertTrue(tp3["uniform_period_single_edge_feasible"])
        self.assertFalse(tp3["exact_duty_single_edge_feasible"])
        self.assertTrue(tp3["exact_half_cycle_duty_achievable"])
        self.assertFalse(tp3["single_edge_sufficient"])
        self.assertTrue(tp3["phase_shaping_required"])
        tp25_50 = lv.analyze_timing_plan(2.5, duty_cycle=0.5)
        self.assertFalse(tp25_50["exact_half_cycle_duty_achievable"])

        # --- P2-01: Negated average-div prompt ("不允许平均分频") MUST still emit uniform_edges_warning! ---
        sid_neg = "ut_r244_neg_" + uuid.uuid4().hex[:6]
        sess_neg = app._get_session(sid_neg)
        self.addCleanup(app._delete_session, sid_neg)
        sess_neg["initial_user_request"] = "要求等间隔2.5分频，不允许平均分频。"
        sess_neg["full_requirement_text"] = "要求等间隔2.5分频，不允许平均分频。"
        nl_u25 = self._build_uniform_2p5_divider()
        r_neg, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_u25, "cycles": 16, "reset_cycles": 1, "assertions": [{"type": "freq_div", "output": "Y", "divisor": 2.5, "require_uniform_edges": False}]},
            sess_neg,
        )
        self.assertIn("uniform_edges_warning", r_neg)

        # --- P2-03: Pure analysis/derivation/selection prompts MUST NOT trigger rev 0 build nudge! ---
        mk_sse = TestRound12RuntimeControls._make_sse_response
        for non_build_prompt in ("仅推导2.5分频的时序关系", "做一下74HC161和74HC191的选型", "先给出设计思路，暂时不做电路"):
            sid_nb = "ut_r244_nb_" + uuid.uuid4().hex[:6]
            sess_nb = app._get_session(sid_nb)
            self.addCleanup(app._delete_session, sid_nb)
            ro4 = [
                mk_sse(reasoning="q1", reasoning_tokens=20, tool_calls=[{"index": 0, "id": "a1", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC00"]}'}}]),
                mk_sse(reasoning="q2", reasoning_tokens=20, tool_calls=[{"index": 0, "id": "a2", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC04"]}'}}]),
                mk_sse(reasoning="q3", reasoning_tokens=20, tool_calls=[{"index": 0, "id": "a3", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC74"]}'}}]),
                mk_sse(reasoning="q4", reasoning_tokens=20, tool_calls=[{"index": 0, "id": "a4", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC161"]}'}}]),
                mk_sse(content="分析完成。", reasoning="done", reasoning_tokens=20),
            ]
            _, bodies_nb = TestRound12RuntimeControls._run_worker(self, sess=sess_nb, user_message=non_build_prompt, replies=ro4, reasoning_effort="auto")
            self.assertNotIn("草稿仍为空（rev 0）且已连续 4 轮仅执行只读查询/推导", json.dumps(bodies_nb[4]["messages"], ensure_ascii=False))

    def test_scheme_b_dual_subproblem_sequential_bench_reuse_and_persistence(self):
        # Single 74HC74 chip limit (only 1 physical IC available!):
        # Sub-problem 1 (2-bit async UP counter / 4-divider) uses 1x 74HC74 -> render -> archive_subboard (releases chip!)
        # Sub-problem 2 (2-bit Johnson / shift divider) reuses the SAME 1x 74HC74 -> render -> archive_subboard!
        sid_sb = "ut_scheme_b_" + uuid.uuid4().hex[:6]
        sess_sb = app._get_session(sid_sb)
        self.addCleanup(app._delete_session, sid_sb)
        sess_sb["inventory_overrides"] = {"74HC74": 1}

        nl_sub1 = {
            "title": "子题1：2位异步二进制加法计数器（4分频）",
            "components": [
                {"id": "U1A", "chip": "74HC74", "unit": "A"},
                {"id": "U1B", "chip": "74HC74", "unit": "B"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
            ],
            "outputs": [{"name": "Q0", "net": "Q0"}, {"name": "Q1", "net": "Q1"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1A.CLR_N", "U1B.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N", "U1B.PRE_N"]},
                {"name": "Q0", "nodes": ["U1A.Q"]},
                {"name": "Q0_N", "nodes": ["U1A.Q_N", "U1A.D", "U1B.CLK"]},
                {"name": "Q1", "nodes": ["U1B.Q"]},
                {"name": "Q1_N", "nodes": ["U1B.Q_N", "U1B.D"]},
            ],
        }
        # Cannot archive before render_schematic!
        r_sim1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_sub1, "cycles": 16, "reset_cycles": 1, "assertions": [{"type": "freq_div", "output": "Q1", "divisor": 4}]},
            sess_sb,
        )
        self.assertTrue(r_sim1["ok"], r_sim1)
        r_pre_arch, _, _ = app._execute_tool("archive_subboard", {"title": "子题1：4分频"}, sess_sb)
        self.assertFalse(r_pre_arch["ok"])
        self.assertEqual(r_pre_arch.get("code"), "RENDER_REQUIRED")

        r_ren1, _, _ = app._execute_tool("render_schematic", {}, sess_sb)
        self.assertTrue(r_ren1["ok"], r_ren1)
        r_arch1, _, meta_a1 = app._execute_tool(
            "archive_subboard",
            {"title": "子题1：2位异步加法计数器（4分频）", "summary": "1×74HC74 异步加法 4 分频，SPEC_PASS"},
            sess_sb,
        )
        self.assertTrue(r_arch1["ok"], r_arch1)
        self.assertEqual(r_arch1["board_id"], "board_1")
        self.assertTrue(r_arch1["inventory_released"])
        self.assertEqual(sess_sb["netlist_rev"], 0)
        self.assertIn("board_archived", meta_a1)

        # Sub-problem 2: 2-bit synchronous Johnson ring counter (00->10->11->01) reusing the SAME 1x 74HC74!
        nl_sub2 = {
            "title": "子题2：2位同步约翰逊环形计数器",
            "components": [
                {"id": "U1A", "chip": "74HC74", "unit": "A"},
                {"id": "U1B", "chip": "74HC74", "unit": "B"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
            ],
            "outputs": [{"name": "J0", "net": "J0"}, {"name": "J1", "net": "J1"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK", "U1B.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1A.CLR_N", "U1B.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N", "U1B.PRE_N"]},
                {"name": "J0", "nodes": ["U1A.Q", "U1B.D"]},
                {"name": "J1", "nodes": ["U1B.Q"]},
                {"name": "J1_N", "nodes": ["U1B.Q_N", "U1A.D"]},
            ],
        }
        r_sim2, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_sub2,
                "cycles": 12,
                "reset_cycles": 1,
                "assertions": [{"type": "output_vector_sequence", "outputs": ["J0", "J1"], "expected": ["00", "10", "11", "01"], "cycle": True}],
            },
            sess_sb,
        )
        self.assertTrue(r_sim2["ok"], r_sim2)
        r_ren2, _, _ = app._execute_tool("render_schematic", {}, sess_sb)
        self.assertTrue(r_ren2["ok"], r_ren2)
        r_arch2, _, _ = app._execute_tool(
            "archive_subboard",
            {"title": "子题2：2位同步约翰逊计数器", "summary": "复用同一片 74HC74，00→10→11→01 循环，SPEC_PASS"},
            sess_sb,
        )
        self.assertTrue(r_arch2["ok"], r_arch2)
        self.assertEqual(len(sess_sb["completed_boards"]), 2)
        self.assertTrue(sess_sb["completed_boards"][0]["svg"].startswith("<svg"))
        self.assertTrue(sess_sb["completed_boards"][1]["svg"].startswith("<svg"))
        self.assertNotEqual(sess_sb["completed_boards"][0]["svg"], sess_sb["completed_boards"][1]["svg"])

        # Fact card & disk snapshot roundtrip preserve both independent sub-boards cleanly!
        fc_sb = app._build_deterministic_delivery_fact_card(sess_sb)
        self.assertIn("已归档 2 块独立子板", fc_sb)
        sess_sb["messages"] = [{"role": "user", "content": "双子题拆板复用测试", "turn_id": "t_sb"}]
        snap_sb = app._snapshot_session(sess_sb)
        app._persist_session_snapshot(sid_sb, snap_sb)
        reloaded_sb = app._load_session_from_disk(sid_sb)
        self.assertIsNotNone(reloaded_sb)
        self.assertEqual(len(reloaded_sb["completed_boards"]), 2)
        self.assertEqual(reloaded_sb["completed_boards"][0]["title"], "子题1：2位异步加法计数器（4分频）")
        self.assertEqual(reloaded_sb["completed_boards"][1]["title"], "子题2：2位同步约翰逊计数器")


class TestRound24_5_AstraP0AndSchemeBTaskLayer(unittest.TestCase):
    """R24.5 + R25: Close Astra's 4 P0s, key P1s, and build true multi-subtask Scheme B scoping (T01-T13)."""

    def _make_async_counter(self, *, trigger_pin: str) -> dict:
        return {
            "title": "异步计数器测试",
            "components": [
                {"id": "U1A", "chip": "74HC74", "unit": "A"},
                {"id": "U1B", "chip": "74HC74", "unit": "B"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "RST_N", "kind": "reset_n", "default": 1},
            ],
            "outputs": [{"name": "Q0", "net": "Q0"}, {"name": "Q1", "net": "Q1"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1A.CLR_N", "U1B.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N", "U1B.PRE_N"]},
                {"name": "Q0", "nodes": ["U1A.Q"] + (["U1B.CLK"] if trigger_pin == "Q" else [])},
                {"name": "Q0_N", "nodes": ["U1A.Q_N", "U1A.D"] + (["U1B.CLK"] if trigger_pin == "Q_N" else [])},
                {"name": "Q1", "nodes": ["U1B.Q"]},
                {"name": "Q1_N", "nodes": ["U1B.Q_N", "U1B.D"]},
            ],
        }

    def _make_healthy_rs_latch(self) -> dict:
        return {
            "title": "RS 消抖动开关",
            "components": [
                {"id": "U1A", "chip": "74HC00", "unit": "A"},
                {"id": "U1B", "chip": "74HC00", "unit": "B"},
            ],
            "inputs": [
                {"name": "S_N", "kind": "signal", "default": 1},
                {"name": "R_N", "kind": "signal", "default": 1},
            ],
            "outputs": [{"name": "Q", "net": "Q"}, {"name": "Q_N", "net": "Q_N"}],
            "nets": [
                {"name": "S_N", "nodes": ["S_N", "U1A.A"]},
                {"name": "R_N", "nodes": ["R_N", "U1B.B"]},
                {"name": "Q", "nodes": ["U1A.Y", "U1B.A"]},
                {"name": "Q_N", "nodes": ["U1B.Y", "U1A.B"]},
            ],
        }

    def test_t01_explicit_render_commits_contradiction_and_blocks_short_window_washout(self):
        sid = "ut_r245_t01_" + uuid.uuid4().hex[:6]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._sync_task_checklist(sess, "用 74HC74 构成两位异步二进制加法计数器，实现 4 分频")
        wrong_down = self._make_async_counter(trigger_pin="Q")
        r_ren, _, _ = app._execute_tool("render_schematic", {"netlist": wrong_down}, sess)
        self.assertFalse(r_ren["ok"], r_ren)
        self.assertEqual(r_ren.get("code"), "REQUIREMENT_CONTRADICTED")
        self.assertTrue(bool(sess.get("requirement_contradictions_by_fp")), "Explicit render MUST persist contradiction!")

        r_sim2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": wrong_down, "cycles": 2, "reset_cycles": 1, "assertions": [{"type": "output_sequence", "output": "Q0", "expected": "01"}]},
            sess,
        )
        self.assertFalse(r_sim2["ok"], f"Short 2-cycle re-run MUST NOT wash out persisted contradiction: {r_sim2}")
        self.assertEqual(r_sim2.get("validation_status"), "SPEC_FAIL")

    def test_t02_first_run_2_cycle_weak_assertion_cannot_certify_wrong_counter(self):
        sid = "ut_r245_t02_" + uuid.uuid4().hex[:6]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._sync_task_checklist(sess, "用 74HC74 构成两位异步二进制加法计数器")
        wrong_down = self._make_async_counter(trigger_pin="Q")
        r_sim2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": wrong_down, "cycles": 2, "reset_cycles": 1, "assertions": [{"type": "output_sequence", "output": "Q0", "expected": "01"}]},
            sess,
        )
        self.assertFalse(r_sim2["ok"], f"2-cycle weak assertion MUST NOT pass wrong down-counter: {r_sim2}")
        self.assertEqual(r_sim2.get("validation_status"), "SPEC_FAIL")
        self.assertTrue(bool(r_sim2.get("requirement_contradictions")))

    def test_t03_exp5_multi_subtask_progress_and_t06_positive_rs_debounce(self):
        sid = "ut_r245_t03_" + uuid.uuid4().hex[:6]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        exp5_tpl = next(t for t in prompts.LAB_TEMPLATES if t["id"] == "exp5")
        app._sync_task_checklist(sess, exp5_tpl["summary"])
        subs = app._get_session_subtasks(sess)
        self.assertEqual(len(subs), 3, f"Exp5 MUST decompose into 3 subtasks: {subs}")

        # T06: Positive RS debounce functional verification!
        rs_nl = self._make_healthy_rs_latch()
        db_v = simulator.verify_rs_debounce_latch(rs_nl)
        self.assertTrue(db_v.get("verified"), db_v)
        r_sim, _, _ = app._execute_tool("simulate_netlist", {"netlist": rs_nl}, sess)
        self.assertTrue(r_sim["ok"], r_sim)
        st_rs = app._evaluate_requirement_states(sess, rs_nl, sess["last_sim"])
        self.assertIn("消抖动开关（置1/置0/保持/抗抖）", st_rs["verified"])
        self.assertEqual(st_rs["contradicted"], [])

        r_ren, _, _ = app._execute_tool("render_schematic", {}, sess)
        self.assertTrue(r_ren["ok"], r_ren)
        # R27 P0-01: SIM_ONLY MUST NOT pass formal archive_subboard!
        r_arch_simonly, _, _ = app._execute_tool("archive_subboard", {"title": "子题1：RS消抖动开关"}, sess)
        self.assertFalse(r_arch_simonly["ok"], r_arch_simonly)
        self.assertEqual(r_arch_simonly.get("code"), "SPEC_PASS_REQUIRED", r_arch_simonly)
        # Pass real RS debounce assertions -> SPEC_PASS -> render -> archive cleanly
        r_spec, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "mode": "seq",
                "cycles": 6,
                "reset_cycles": 0,
                "vectors": [{"S_N": s, "R_N": r} for s, r in [(1, 0), (1, 1), (0, 1), (1, 1), (1, 0), (1, 1)]],
                "assertions": [{"type": "output_sequence", "output": "Q", "expected": "001100", "contains": False}],
            },
            sess,
        )
        self.assertTrue(r_spec["ok"], r_spec)
        r_ren2, _, _ = app._execute_tool("render_schematic", {}, sess)
        self.assertTrue(r_ren2["ok"], r_ren2)
        r_arch, _, _ = app._execute_tool("archive_subboard", {"title": "子题1：RS消抖动开关"}, sess)
        self.assertTrue(r_arch["ok"], r_arch)
        self.assertEqual(len(r_arch.get("pending_subtasks") or []), 2)
        fc = app._build_deterministic_delivery_fact_card(sess)
        self.assertIn("已完成 1/3 项必做子题", fc)
        self.assertIn("✓ 子题 1", fc)
        self.assertIn("○ 子题 2", fc)

    def test_t04_opposing_subtasks_up_and_down_counters_do_not_cross_contradict(self):
        sid = "ut_r245_t04_" + uuid.uuid4().hex[:6]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        sess["inventory_overrides"] = {"74HC74": 1}
        app._sync_task_checklist(
            sess,
            "1. 用 74HC74 设计两位异步二进制加法计数器。2. 用 74HC74 设计两位异步二进制减法计数器。",
        )
        subs = app._get_session_subtasks(sess)
        self.assertEqual(len(subs), 2, subs)

        up_nl = self._make_async_counter(trigger_pin="Q_N")
        up_nl["title"] = "子题1：两位异步加法计数器"
        r_s1, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": up_nl,
                "cycles": 16,
                "reset_cycles": 1,
                "assertions": [{"type": "output_vector_sequence", "outputs": ["Q1", "Q0"], "expected": ["00", "01", "10", "11"], "cycle": True}],
            },
            sess,
        )
        self.assertTrue(r_s1["ok"], r_s1)
        r_r1, _, _ = app._execute_tool("render_schematic", {}, sess)
        self.assertTrue(r_r1["ok"], r_r1)
        r_a1, _, _ = app._execute_tool("archive_subboard", {"title": "子题1：加法计数器", "subtask_id": "sub_1"}, sess)
        self.assertTrue(r_a1["ok"], r_a1)

        down_nl = self._make_async_counter(trigger_pin="Q")
        down_nl["title"] = "子题2：两位异步减法计数器"
        r_s2, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": down_nl,
                "cycles": 16,
                "reset_cycles": 1,
                "assertions": [{"type": "output_vector_sequence", "outputs": ["Q1", "Q0"], "expected": ["00", "11", "10", "01"], "cycle": True}],
            },
            sess,
        )
        self.assertTrue(r_s2["ok"], r_s2)
        r_r2, _, _ = app._execute_tool("render_schematic", {}, sess)
        self.assertTrue(r_r2["ok"], r_r2)
        r_a2, _, _ = app._execute_tool("archive_subboard", {"title": "子题2：减法计数器", "subtask_id": "sub_2"}, sess)
        self.assertTrue(r_a2["ok"], r_a2)
        self.assertEqual(len(r_a2.get("pending_subtasks") or []), 0)

    def test_t05_task_switch_clears_old_contradictions_and_boards(self):
        sid = "ut_r245_t05_" + uuid.uuid4().hex[:6]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._sync_task_checklist(sess, "用 74HC74 构成两位异步二进制加法计数器")
        down_nl = self._make_async_counter(trigger_pin="Q")
        r_fail, _, _ = app._execute_tool("simulate_netlist", {"netlist": down_nl, "cycles": 16, "reset_cycles": 1}, sess)
        self.assertFalse(r_fail["ok"], r_fail)
        self.assertTrue(bool(sess.get("requirement_contradictions_by_fp")))

        # Explicit task switch with natural wording "换个任务"
        app._sync_task_checklist(sess, "换个任务，用 74HC74 构成两位异步二进制减法计数器")
        self.assertEqual(sess["task_epoch"], 2)
        self.assertEqual(sess["requirement_contradictions_by_fp"], {})
        r_ok, _, _ = app._execute_tool("simulate_netlist", {"netlist": down_nl, "cycles": 16, "reset_cycles": 1}, sess)
        self.assertTrue(r_ok["ok"], f"Switched down-counter task MUST NOT inherit old up-counter contradiction: {r_ok}")

    def test_t07_t08_led_polarity_and_shift_width_guards(self):
        sid = "ut_r245_t08_" + uuid.uuid4().hex[:6]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._sync_task_checklist(sess, "设计 4 盏 LED 流水灯，始终 3 亮 1 暗，右移")
        # Active-LOW LEDs (Anode=VCC, Cathode driven by L0..L3)
        nl_act_low = {
            "title": "低有效四灯测试",
            "components": [
                {"id": "D0", "chip": "LED"}, {"id": "D1", "chip": "LED"},
                {"id": "D2", "chip": "LED"}, {"id": "D3", "chip": "LED"},
            ],
            "inputs": [
                {"name": "L0", "kind": "signal", "default": 0},
                {"name": "L1", "kind": "signal", "default": 0},
                {"name": "L2", "kind": "signal", "default": 0},
                {"name": "L3", "kind": "signal", "default": 1},
            ],
            "outputs": [
                {"name": "L0", "net": "L0"}, {"name": "L1", "net": "L1"},
                {"name": "L2", "net": "L2"}, {"name": "L3", "net": "L3"},
            ],
            "nets": [
                {"name": "VCC", "nodes": ["VCC", "D0.A", "D1.A", "D2.A", "D3.A"]},
                {"name": "L0", "nodes": ["L0", "D0.K"]},
                {"name": "L1", "nodes": ["L1", "D1.K"]},
                {"name": "L2", "nodes": ["L2", "D2.K"]},
                {"name": "L3", "nodes": ["L3", "D3.K"]},
            ],
        }
        pol = app._get_led_active_polarities(nl_act_low)
        self.assertEqual(pol.get("L0"), 0)
        fp = app._canonical_netlist_fp(nl_act_low)
        sess["draft_netlist"] = nl_act_low
        sess["netlist_rev"] = 1
        sess["validated_rev"] = 1
        sess["spec_validated_rev"] = 1
        # T08: 1110 on active-LOW LEDs is only 1 LIT / 3 DARK -> MUST NOT certify "3 亮 1 暗"!
        sess["verified_assertions_by_fp"][fp] = [{
            "assertion": {
                "type": "output_vector_sequence",
                "outputs": ["L0", "L1", "L2", "L3"],
                "expected": ["1110", "0111", "1011", "1101"],
                "cycle": True,
            },
            "result": {},
            "run_epoch": 1,
        }]
        st_wrong_pol = app._evaluate_requirement_states(sess, nl_act_low, {})
        self.assertNotIn("3 亮 1 暗", st_wrong_pol["verified"], st_wrong_pol)
        # T07: 3-output vector MUST NOT certify 4-lamp shift_dir!
        sess["verified_assertions_by_fp"][fp] = [{
            "assertion": {
                "type": "output_vector_sequence",
                "outputs": ["L0", "L1", "L2"],
                "expected": ["001", "100", "010"],
                "cycle": True,
            },
            "result": {},
            "run_epoch": 1,
        }]
        st_3w = app._evaluate_requirement_states(sess, nl_act_low, {})
        self.assertNotIn("移位方向（右移）", st_3w["verified"], st_3w)
        # Active-LOW with 3 zeros + 1 one ("0001" -> "1000" -> "0100" -> "0010") IS 3 lit, 1 dark, right shift!
        sess["verified_assertions_by_fp"][fp] = [{
            "assertion": {
                "type": "output_vector_sequence",
                "outputs": ["L0", "L1", "L2", "L3"],
                "expected": ["0001", "1000", "0100", "0010"],
                "cycle": True,
            },
            "result": {},
            "run_epoch": 1,
        }]
        st_good = app._evaluate_requirement_states(sess, nl_act_low, {})
        self.assertIn("3 亮 1 暗", st_good["verified"], st_good)
        self.assertIn("移位方向（右移）", st_good["verified"], st_good)

    def test_t09_exact_fraction_and_negation_requirement_extraction(self):
        r_frac = app._extract_general_requirements("用 74HC161 实现 5/2 分频")
        fds = [r["params"]["divisor"] for r in r_frac if r.get("kind") == "freq_div"]
        self.assertEqual(fds, [2.5], r_frac)

        r_neg = app._extract_general_requirements("不需要 4 分频，仅做译码电路")
        self.assertEqual([r for r in r_neg if r.get("kind") == "freq_div"], [], r_neg)

        r_bad = app._extract_general_requirements("设计 2.50000000000000001 分频")
        self.assertEqual([r for r in r_bad if r.get("kind") == "freq_div"], [], r_bad)

    def test_t10_distinct_subtasks_same_elec_fp_and_t13_coupled_not_split(self):
        # T13: Coupled systems MUST NOT be split into independent subtasks!
        exp8_tpl = next(t for t in prompts.LAB_TEMPLATES if t["id"] == "exp8")
        exp9_tpl = next(t for t in prompts.LAB_TEMPLATES if t["id"] == "exp9")
        self.assertEqual(app._extract_subtasks(exp8_tpl["summary"]), [])
        self.assertEqual(app._extract_subtasks(exp9_tpl["summary"]), [])
        self.assertEqual(app._extract_subtasks("1. 设计分频器 2. 分频器输出作为流水灯的时钟驱动四灯"), [])

        # T10: Two distinct subtasks with identical netlist fingerprint & rev=1 can BOTH archive!
        sid = "ut_r245_t10_" + uuid.uuid4().hex[:6]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._sync_task_checklist(sess, "1. 用与非门搭建 RS 消抖开关。2. 用同一与非门 RS 开关完成保持特性测试。")
        rs_nl = self._make_healthy_rs_latch()
        for sub_id, ttl in (("sub_1", "子题1：RS消抖"), ("sub_2", "子题2：RS保持")):
            r_s, _, _ = app._execute_tool(
                "simulate_netlist",
                {
                    "netlist": rs_nl,
                    "mode": "seq",
                    "cycles": 6,
                    "reset_cycles": 0,
                    "vectors": [{"S_N": s, "R_N": r} for s, r in [(1, 0), (1, 1), (0, 1), (1, 1), (1, 0), (1, 1)]],
                    "assertions": [{"type": "output_sequence", "output": "Q", "expected": "001100", "contains": False}],
                },
                sess,
            )
            self.assertTrue(r_s["ok"], r_s)
            r_r, _, _ = app._execute_tool("render_schematic", {}, sess)
            self.assertTrue(r_r["ok"], r_r)
            r_a, _, _ = app._execute_tool("archive_subboard", {"title": ttl, "subtask_id": sub_id}, sess)
            self.assertTrue(r_a["ok"], r_a)
            self.assertNotEqual(r_a.get("code"), "ALREADY_ARCHIVED")
        self.assertEqual(len(sess["completed_boards"]), 2)


class TestDesktopRuntimeConfigAndSettings(unittest.TestCase):
    """Verify decoupled runtime_config, orthogonal provider/harness profiles, Strata tuning, and desktop token auth."""

    def test_settings_validation_api_key_masking_and_orthogonal_profiles(self):
        import tempfile
        import runtime_config

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base_dir = Path(td)
            # Custom local small model keeps small_model_guarded profile!
            saved = runtime_config.save_settings(
                {
                    "provider_mode": "custom_local",
                    "harness_profile": "small_model_guarded",
                    "llm": {
                        "base_url": "http://127.0.0.1:11434/v1",
                        "model": "qwen2.5:14b",
                        "api_key": "demo-key-placeholder-0001",
                        "max_tokens": 999999,
                    },
                    "strata": {
                        "max_context": 131072,
                        "prefill_chunk": 2048,
                        "vram_reserve_mib": 700,
                        "presence_penalty": 0.5,
                    },
                },
                base_dir,
            )
            self.assertEqual(saved["provider_mode"], "custom_local")
            self.assertEqual(saved["harness_profile"], "small_model_guarded")
            self.assertEqual(saved["llm"]["base_url"], "http://127.0.0.1:11434")
            self.assertEqual(saved["llm"]["max_tokens"], 65536)  # Clamped safely
            ui_cfg = runtime_config.sanitize_settings_for_ui(saved)
            self.assertEqual(ui_cfg["llm"]["api_key"], "")
            self.assertTrue(ui_cfg["llm"]["has_api_key"])
            self.assertNotIn("placeholder", ui_cfg["llm"]["api_key_masked"])

            # Preserve existing key when UI sends __KEEP_EXISTING__
            saved2 = runtime_config.save_settings(
                {"harness_profile": "lightweight", "llm": {"api_key": "__KEEP_EXISTING__"}},
                base_dir,
            )
            self.assertEqual(saved2["harness_profile"], "lightweight")
            self.assertEqual(saved2["llm"]["api_key"], "demo-key-placeholder-0001")

            # Prompt profile switch: lightweight is shorter yet preserves deterministic chip/ERC/sim contract
            p_guard = prompts.get_system_prompt(harness_profile="small_model_guarded")
            p_light = prompts.get_system_prompt(harness_profile="lightweight")
            self.assertLess(len(p_light), len(p_guard))
            self.assertIn("simulate_netlist", p_light)
            self.assertIn("render_schematic", p_light)
            self.assertIn("archive_subboard", p_light)

    def test_strata_server_json_safe_patch_and_backup(self):
        import tempfile
        import runtime_config

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            srv_p = Path(td) / "server.json"
            srv_p.write_text(
                json.dumps({
                    "port": 8080,
                    "args": ["--max-context", "32768", "--kv", "k8v4", "--prefill", "512"],
                    "vision": {"gpu": True},
                    "env": {"STRATA_RAM_KEEP_GIB": "4"},
                }),
                encoding="utf-8",
            )
            cfg = runtime_config.default_settings()["strata"]
            cfg["server_config_path"] = str(srv_p)
            cfg["max_context"] = 131072
            cfg["kv_type"] = "q4_0"
            cfg["prefill_chunk"] = 2048
            cfg["vision_cpu"] = True
            cfg["ram_keep_gib"] = 5
            res = runtime_config.apply_strata_server_config(cfg, restart_and_verify=False)
            self.assertTrue(res["ok"], res)
            self.assertTrue(Path(res["backup_path"]).is_file())
            updated = json.loads(srv_p.read_text(encoding="utf-8"))
            self.assertIn("131072", updated["args"])
            self.assertIn("q4_0", updated["args"])
            self.assertIn("2048", updated["args"])
            self.assertFalse(updated["vision"]["gpu"])
            self.assertEqual(updated["env"]["STRATA_RAM_KEEP_GIB"], "5")

    def test_desktop_sidecar_config_and_settings_modal_regression(self):
        import tempfile
        import runtime_config

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            self.assertEqual(runtime_config.load_desktop_sidecar_config(root), {})
            (root / "desktop_config.json").write_text("{bad json", encoding="utf-8")
            self.assertEqual(runtime_config.load_desktop_sidecar_config(root), {})
            (root / "desktop_config.json").write_text(
                json.dumps({
                    "data_dir": str(root / "portable_data"),
                    "auto_start_strata": True,
                    "managed_strata_cmd": str(root / "start.cmd"),
                    "managed_strata_profile": "128k",
                }),
                encoding="utf-8",
            )
            loaded = runtime_config.load_desktop_sidecar_config(root)
            self.assertEqual(loaded["data_dir"], str(root / "portable_data"))
            self.assertTrue(loaded["auto_start_strata"])
            self.assertEqual(loaded["managed_strata_profile"], "128k")

        # Frontend regression: Settings modal MUST NOT call undefined openModal()
        html = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("openModal(", html)
        self.assertIn('$("settingsModal").classList.add("open")', html)
        self.assertIn('d.strata_status === "starting"', html)
        self.assertIn("closeConfirmModal", html)
        self.assertIn("__dlaOpenClosePrompt", html)
        self.assertIn("cfgCloseAction", html)

        # Desktop close_action persistence & validation
        with tempfile.TemporaryDirectory() as td_ca:
            bdir = Path(td_ca)
            s_def = runtime_config.load_settings(bdir)
            self.assertEqual(s_def["desktop"]["close_action"], "ask")
            s_tray = runtime_config.save_settings({"desktop": {"close_action": "minimize_to_tray"}}, bdir)
            self.assertEqual(s_tray["desktop"]["close_action"], "minimize_to_tray")
            s_bad = runtime_config.save_settings({"desktop": {"close_action": "invalid_mode"}}, bdir)
            self.assertEqual(s_bad["desktop"]["close_action"], "minimize_to_tray")

        # Health endpoint surfaces "starting" while managed local Strata is warming up
        old_ms = app._get_managed_strata_status()
        old_url = app._STRATA_URL
        try:
            app._STRATA_URL = "http://127.0.0.1:1"
            app._set_managed_strata_status("starting", "正在后台静默启动本地 Strata...")
            with patch.object(app, "_http_get_json", side_effect=ConnectionRefusedError("starting")):
                h = app._check_strata_health(force=True)
            self.assertEqual(h["strata_status"], "starting")
            self.assertFalse(h["strata_ready"])
        finally:
            app._STRATA_URL = old_url
            app._set_managed_strata_status(old_ms.get("status", "idle"), old_ms.get("message", ""))

    def test_desktop_close_choice_auth_multi_instance_lease_and_token_redaction(self):
        import io
        import tempfile
        from http.server import ThreadingHTTPServer

        # 1. Multi-instance managed Strata lease handoff (P1-05):
        #    Owner A starts Strata -> User B joins -> A exits (keep running) -> B exits (stops Strata!)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            lf = Path(td) / "test_handoff_lease.json"
            stopped_calls: list[tuple[str, str]] = []
            my_pid = os.getpid()
            other_pid = my_pid + 999999  # simulated peer PID
            lf.write_text(
                json.dumps({
                    "users": [other_pid, my_pid],
                    "owners": [other_pid],
                    "managed": True,
                    "cmd": "fake_strata.cmd",
                    "profile": "128k",
                }),
                encoding="utf-8",
            )
            # Simulate peer A already gone (_is_pid_alive(other_pid) == False), leaving B (my_pid) as last user
            with patch.object(app, "_is_pid_alive", side_effect=lambda p: p == my_pid):
                did_stop = app._update_strata_lease_file(
                    "release_and_stop",
                    owns_strata=False,
                    lease_file=lf,
                    stop_fn=lambda c, pr: stopped_calls.append((c, pr)),
                )
            self.assertTrue(did_stop)
            self.assertEqual(stopped_calls, [("fake_strata.cmd", "128k")])
            self.assertFalse(lf.exists())

        # 2. P0-04: CLI/override URL to a different host MUST NOT inherit stored cloud api_key
        old_url = app._STRATA_URL
        old_cli = app._CLI_STRATA_OVERRIDE
        old_ubd = app.USER_BASE_DIR
        with tempfile.TemporaryDirectory() as td_k:
            try:
                app.USER_BASE_DIR = Path(td_k)
                import runtime_config
                runtime_config.save_settings(
                    {
                        "provider_mode": "cloud",
                        "llm": {
                            "base_url": "https://api.example.com",
                            "model": "demo-m",
                            "api_key": "demo-secret-key-xyz",
                        },
                    },
                    app.USER_BASE_DIR,
                )
                app._STRATA_URL = "http://127.0.0.1:19999"
                app._CLI_STRATA_OVERRIDE = True
                rt_ov = app._active_llm_runtime()
                self.assertEqual(rt_ov["api_key"], "")
            finally:
                app._STRATA_URL = old_url
                app._CLI_STRATA_OVERRIDE = old_cli
                app.USER_BASE_DIR = old_ubd

        # 3. P0-05 + P1-07: Desktop close-choice auth, cross-port Origin, strict bool, and verbose token redaction
        old_tok = app._AUTH_TOKEN
        with app._CLIENT_LOCK:
            old_ctrl = dict(app._DESKTOP_CONTROLLER)
        called: list[str] = []
        srv = ThreadingHTTPServer(("127.0.0.1", 0), app.AgentHTTPHandler)
        port = int(srv.server_address[1])
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            app._AUTH_TOKEN = "ut-secret-tok-9876"
            with app._CLIENT_LOCK:
                app._DESKTOP_CONTROLLER.clear()
                app._DESKTOP_CONTROLLER.update({
                    "is_desktop": True,
                    "tray_supported": True,
                    "hide_to_tray": lambda: called.append("hide"),
                    "exit_app": lambda: called.append("exit"),
                })

            def _req(payload: dict[str, Any], headers: dict[str, str] | None = None):
                hdrs = {"Content-Type": "application/json"}
                if headers:
                    hdrs.update(headers)
                r = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/desktop/close-choice",
                    data=json.dumps(payload).encode("utf-8"),
                    headers=hdrs,
                    method="POST",
                )
                try:
                    with NO_PROXY_OPENER.open(r, timeout=3.0) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    return exc.code, json.loads(exc.read().decode("utf-8"))

            # Missing Origin -> 403
            st_noorig, _ = _req({"action": "minimize_to_tray", "remember": False})
            self.assertEqual(st_noorig, 403)
            # Missing token (with valid Origin) -> 401
            st_no, _ = _req({"action": "minimize_to_tray", "remember": False}, {"Origin": f"http://127.0.0.1:{port}"})
            self.assertEqual(st_no, 401)
            # Wrong token (with valid Origin) -> 401
            st_bad, _ = _req(
                {"action": "minimize_to_tray", "remember": False},
                {"X-DLA-Token": "wrong", "Origin": f"http://127.0.0.1:{port}"},
            )
            self.assertEqual(st_bad, 401)
            # Cross-port loopback Origin -> 403
            st_xport, _ = _req(
                {"action": "minimize_to_tray", "remember": False},
                {"X-DLA-Token": "ut-secret-tok-9876", "Origin": "http://127.0.0.1:9999"},
            )
            self.assertEqual(st_xport, 403)
            # Non-boolean remember -> 400
            st_str, _ = _req(
                {"action": "minimize_to_tray", "remember": "false"},
                {"X-DLA-Token": "ut-secret-tok-9876", "Origin": f"http://127.0.0.1:{port}"},
            )
            self.assertEqual(st_str, 400)
            # Valid request -> 200 and fires hide_to_tray callback
            st_ok, body_ok = _req(
                {"action": "minimize_to_tray", "remember": False},
                {"X-DLA-Token": "ut-secret-tok-9876", "Origin": f"http://127.0.0.1:{port}"},
            )
            self.assertEqual(st_ok, 200, body_ok)
            time.sleep(0.08)
            self.assertEqual(called, ["hide"])

            # Verbose log redaction check
            buf = io.StringIO()
            with patch.dict(os.environ, {"DLA_VERBOSE": "1"}), patch.object(sys, "stderr", buf):
                req_idx = urllib.request.Request(f"http://127.0.0.1:{port}/?token=ut-secret-tok-9876", method="GET")
                with NO_PROXY_OPENER.open(req_idx, timeout=3.0) as resp_i:
                    resp_i.read()
            log_out = buf.getvalue()
            self.assertNotIn("ut-secret-tok-9876", log_out)
            self.assertIn("token=<redacted>", log_out)

            # Strata setup guide endpoint + packaging/server.example.json integrity
            req_g = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/strata/guide",
                headers={"X-DLA-Token": "ut-secret-tok-9876"},
                method="GET",
            )
            with NO_PROXY_OPENER.open(req_g, timeout=3.0) as resp_g:
                guide_d = json.loads(resp_g.read().decode("utf-8"))
            self.assertTrue(guide_d.get("ok"))
            self.assertIn("github.com/Niko1221/Strata/releases", guide_d["links"]["strata_releases"])
            self.assertIn("modelscope.cn", guide_d["links"]["model_modelscope"])
            self.assertIn("huggingface.co", guide_d["links"]["model_huggingface"])
            tpl_parsed = json.loads(guide_d["server_example_json"])
            self.assertEqual(tpl_parsed["port"], 8080)
            self.assertIn("131072", tpl_parsed["args"])
            ex_file = SOURCE_ROOT / "packaging" / "server.example.json"
            if ex_file.is_file():
                ex_parsed = json.loads(ex_file.read_text(encoding="utf-8"))
                self.assertEqual(ex_parsed["model_name"], "qwen4-35b-a3b-compact")

            # POST /api/updates/apply: missing Origin -> 403, missing token -> 401, cross-port Origin -> 403, query token -> 401
            req_u_noorig = urllib.request.Request(f"http://127.0.0.1:{port}/api/updates/apply", data=b"{}", method="POST")
            try:
                NO_PROXY_OPENER.open(req_u_noorig, timeout=3.0)
                self.fail("Expected 403 on missing Origin")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 403)

            req_u_no = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/updates/apply",
                data=b"{}",
                headers={"Origin": f"http://127.0.0.1:{port}"},
                method="POST",
            )
            try:
                NO_PROXY_OPENER.open(req_u_no, timeout=3.0)
                self.fail("Expected 401 on missing token")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 401)

            req_u_qs = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/updates/apply?token=ut-secret-tok-9876",
                data=b"{}",
                headers={"Origin": f"http://127.0.0.1:{port}"},
                method="POST",
            )
            try:
                NO_PROXY_OPENER.open(req_u_qs, timeout=3.0)
                self.fail("Expected 401 when passing token via query string on /api/updates/apply")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 401)

            req_u_xp = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/updates/apply",
                data=b"{}",
                headers={"X-DLA-Token": "ut-secret-tok-9876", "Origin": "http://127.0.0.1:9999"},
                method="POST",
            )
            try:
                NO_PROXY_OPENER.open(req_u_xp, timeout=3.0)
                self.fail("Expected 403 on cross-port Origin")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 403)

            # Active run conflict -> 409 when allow_interrupt_runs not set
            with app._CLIENT_LOCK:
                prev_ar = int(app._CLIENT_STATE.get("active_runs") or 0)
                app._CLIENT_STATE["active_runs"] = 1
            try:
                req_u_ar = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/updates/apply",
                    data=json.dumps({"expected_tag": "v0.2.2"}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-DLA-Token": "ut-secret-tok-9876",
                        "Origin": f"http://127.0.0.1:{port}",
                    },
                    method="POST",
                )
                try:
                    NO_PROXY_OPENER.open(req_u_ar, timeout=3.0)
                    self.fail("Expected 409 on active runs")
                except urllib.error.HTTPError as exc:
                    self.assertEqual(exc.code, 409)
            finally:
                with app._CLIENT_LOCK:
                    app._CLIENT_STATE["active_runs"] = prev_ar

            # Missing expected_tag -> 400
            req_u_notag = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/updates/apply",
                data=b"{}",
                headers={
                    "Content-Type": "application/json",
                    "X-DLA-Token": "ut-secret-tok-9876",
                    "Origin": f"http://127.0.0.1:{port}",
                },
                method="POST",
            )
            try:
                NO_PROXY_OPENER.open(req_u_notag, timeout=3.0)
                self.fail("Expected 400 on missing expected_tag")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 400)

            # Missing Origin on /api/desktop/close-choice also -> 403
            st_no, _ = _req({"action": "minimize_to_tray", "remember": False})
            self.assertEqual(st_no, 403)
        finally:
            srv.shutdown()
            srv.server_close()
            app._AUTH_TOKEN = old_tok
            with app._CLIENT_LOCK:
                app._DESKTOP_CONTROLLER.clear()
                app._DESKTOP_CONTROLLER.update(old_ctrl)

    def test_self_updater_security_and_zip_guards(self):
        import hashlib
        import io
        import stat
        import tempfile
        import zipfile
        import runtime_config

        # 1. URL allowlist + per-hop redirect handler checks
        good_url = f"https://github.com/{runtime_config.DEFAULT_UPDATE_REPO}/releases/download/v0.2.2/DigitalLogicAgent-Windows-x64.zip"
        self.assertTrue(runtime_config._validate_trusted_release_url(good_url))
        self.assertFalse(runtime_config._validate_trusted_release_url(good_url.replace("https://", "http://")))
        self.assertFalse(runtime_config._validate_trusted_release_url("https://github.com/evil/repo/releases/download/v1/a.zip"))
        self.assertFalse(runtime_config._validate_trusted_release_url("https://evil.com/releases/download/v1/a.zip"))
        self.assertTrue(runtime_config._validate_final_download_url("https://objects.githubusercontent.com/github-production-release-asset/foo"))
        self.assertFalse(runtime_config._validate_final_download_url("https://evil.com/foo.zip"))
        redir = runtime_config._TrustedGitHubRedirectHandler(allow_api=False)
        with self.assertRaises(urllib.error.URLError):
            redir.redirect_request(urllib.request.Request(good_url), None, 302, "Found", {}, "http://objects.githubusercontent.com/a.zip")
        with self.assertRaises(urllib.error.URLError):
            redir.redirect_request(urllib.request.Request(good_url), None, 302, "Found", {}, "https://evil.example/a.zip")

        # 2. Strict non-downgrading SHA-256 verification (missing, duplicate, malformed, mismatch!)
        h_good = "a" * 64
        h_bad = "b" * 64
        got_h, got_err = runtime_config._parse_sha256sums(f"{h_good}  DigitalLogicAgent-Windows-x64.zip\n", "DigitalLogicAgent-Windows-x64.zip")
        self.assertEqual(got_h, h_good)
        self.assertEqual(got_err, "")
        dup_h, dup_err = runtime_config._parse_sha256sums(
            f"{h_good}  DigitalLogicAgent-Windows-x64.zip\n{h_bad}  DigitalLogicAgent-Windows-x64.zip\n",
            "DigitalLogicAgent-Windows-x64.zip",
        )
        self.assertEqual(dup_h, "")
        self.assertIn("重复", dup_err)

        sha_none, err_none = runtime_config._extract_asset_sha256({"name": "a.zip", "digest": ""}, [])
        self.assertEqual(sha_none, "")
        self.assertIn("SHA-256", err_none)
        sha_mal, err_mal = runtime_config._extract_asset_sha256({"name": "a.zip", "digest": "sha256:not-hex"}, [])
        self.assertEqual(sha_mal, "")
        self.assertIn("异常", err_mal)

        class _FakeResp(io.BytesIO):
            def __init__(self, data: bytes, url: str):
                super().__init__(data)
                self._url = url
            def geturl(self) -> str:
                return self._url
            def __enter__(self):
                return self
            def __exit__(self, *a):
                self.close()

        sums_url = f"https://github.com/{runtime_config.DEFAULT_UPDATE_REPO}/releases/download/v0.2.2/SHA256SUMS.txt"
        mismatch_opener = type("_M", (), {"open": lambda self, req, timeout=10: _FakeResp(f"{h_bad}  a.zip\n".encode(), req.full_url)})()
        with patch.object(runtime_config, "_safe_https_opener", return_value=mismatch_opener):
            sha_mm, err_mm = runtime_config._extract_asset_sha256(
                {"name": "a.zip", "digest": f"sha256:{h_good}"},
                [{"name": "SHA256SUMS.txt", "download_url": sums_url}],
            )
        self.assertEqual(sha_mm, "")
        self.assertIn("不一致", err_mm)

        # 3. Safe ZIP extraction: Zip-Slip, symlink, Windows reserved name, case collision, incomplete structure, desktop_config strip
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            z_slip = root / "slip.zip"
            with zipfile.ZipFile(z_slip, "w") as zf:
                zf.writestr("../evil.exe", b"boom")
            ok_s, err_s = runtime_config._safe_extract_windows_zip(z_slip, root / "out_slip")
            self.assertFalse(ok_s)
            self.assertIn("非法", err_s)

            z_sym = root / "sym.zip"
            with zipfile.ZipFile(z_sym, "w") as zf:
                zi = zipfile.ZipInfo("DigitalLogicAgent.exe")
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(zi, b"target")
            ok_l, err_l = runtime_config._safe_extract_windows_zip(z_sym, root / "out_sym")
            self.assertFalse(ok_l)
            self.assertIn("符号链接", err_l)

            z_ci = root / "ci.zip"
            with zipfile.ZipFile(z_ci, "w") as zf:
                zf.writestr("_internal/Foo.txt", b"1")
                zf.writestr("_internal/foo.txt", b"2")
            ok_ci, err_ci = runtime_config._safe_extract_windows_zip(z_ci, root / "out_ci")
            self.assertFalse(ok_ci)
            self.assertIn("冲突", err_ci)

            z_res = root / "res.zip"
            with zipfile.ZipFile(z_res, "w") as zf:
                zf.writestr("_internal/NUL.txt", b"x")
            ok_res, err_res = runtime_config._safe_extract_windows_zip(z_res, root / "out_res")
            self.assertFalse(ok_res)
            self.assertIn("保留设备名", err_res)

            # Valid bundle strips desktop_config.json and passes structure check
            z_ok = root / "good.zip"
            with zipfile.ZipFile(z_ok, "w") as zf:
                zf.writestr("DigitalLogicAgent.exe", b"MZ_FAKE_EXE_BYTES")
                zf.writestr("_internal/app.py", b"# ok")
                zf.writestr("desktop_config.json", b'{"data_dir":"evil"}')
            out_ok = root / "out_ok"
            ok_g, err_g = runtime_config._safe_extract_windows_zip(z_ok, out_ok)
            self.assertTrue(ok_g, err_g)
            self.assertTrue((out_ok / "DigitalLogicAgent.exe").is_file())
            self.assertTrue((out_ok / "_internal" / "app.py").is_file())
            self.assertFalse((out_ok / "desktop_config.json").exists())

            # Downloaded bytes SHA-256 mismatch deletes file & fails closed
            bad_dl_opener = type("_B", (), {"open": lambda self, req, timeout=10: _FakeResp(b"corrupted", "https://objects.githubusercontent.com/a.zip")})()
            dl_target = root / "corrupt.zip"
            with patch.object(runtime_config, "_safe_https_opener", return_value=bad_dl_opener):
                ok_dl_bad, err_dl_bad = runtime_config._download_verified_file(good_url, dl_target, h_good)
            self.assertFalse(ok_dl_bad)
            self.assertIn("SHA-256", err_dl_bad)
            self.assertFalse(dl_target.exists())

            # 4. Source/unfrozen mode MUST be refused
            res_dev = runtime_config.apply_stable_update(current_version="0.2.0", _frozen_override=False)
            self.assertFalse(res_dev["ok"])

            # 5. Mocked apply_stable_update (Windows same-volume staging + Event sync + version mismatch check)
            if os.name == "nt":
                zip_bytes = z_ok.read_bytes()
                zip_sha = hashlib.sha256(zip_bytes).hexdigest()
                fake_install = root / "install_dir"
                fake_install.mkdir()
                (fake_install / "DigitalLogicAgent.exe").write_bytes(b"OLD_EXE")
                (fake_install / "desktop_config.json").write_text('{"data_dir":"keep"}', encoding="utf-8")
                fake_ubd = root / "user_base"
                exit_ev = threading.Event()
                spawned_cmds: list[list[str]] = []

                class _FakeProc:
                    def wait(self, timeout=None):
                        return 0
                    def poll(self):
                        return 0

                class _FakeOpener:
                    def open(self, req, timeout=10):
                        u = req.full_url
                        if u.endswith("SHA256SUMS.txt"):
                            return _FakeResp(f"{zip_sha}  DigitalLogicAgent-Windows-x64.zip\n".encode("utf-8"), u)
                        return _FakeResp(zip_bytes, "https://objects.githubusercontent.com/asset/good.zip")

                fake_check = {
                    "ok": True,
                    "current_version": "0.2.0",
                    "latest_version": "0.2.2",
                    "tag_name": "v0.2.2",
                    "has_update": True,
                    "self_update_asset": {
                        "name": "DigitalLogicAgent-Windows-x64.zip",
                        "download_url": good_url,
                        "digest": f"sha256:{zip_sha}",
                    },
                    "recommended_asset": {
                        "name": "DigitalLogicAgent-Windows-x64.zip",
                        "download_url": good_url,
                        "digest": f"sha256:{zip_sha}",
                    },
                    "assets": [{"name": "SHA256SUMS.txt", "download_url": sums_url}],
                }
                with (
                    patch.object(runtime_config, "check_stable_update", return_value=fake_check),
                    patch.object(runtime_config, "_safe_https_opener", return_value=_FakeOpener()),
                    patch.object(runtime_config.subprocess, "Popen", side_effect=lambda cmd, **kw: (spawned_cmds.append(list(cmd)), _FakeProc())[1]),
                ):
                    # Version tag mismatch rejected cleanly
                    res_tag_mm = runtime_config.apply_stable_update(
                        current_version="0.2.0",
                        expected_tag="v0.2.1",
                        user_base_dir=fake_ubd,
                        install_dir=fake_install,
                        exit_callback=exit_ev.set,
                        _frozen_override=True,
                    )
                    self.assertFalse(res_tag_mm["ok"])
                    self.assertEqual(res_tag_mm.get("code"), "VERSION_CHANGED")

                    res_apply = runtime_config.apply_stable_update(
                        current_version="0.2.0",
                        expected_tag="v0.2.2",
                        user_base_dir=fake_ubd,
                        install_dir=fake_install,
                        exit_callback=exit_ev.set,
                        _frozen_override=True,
                    )
                self.assertTrue(res_apply["ok"], res_apply)
                self.assertTrue(res_apply["restarting"])
                self.assertEqual(res_apply["sha256"], zip_sha)
                self.assertEqual(len(spawned_cmds), 1)
                self.assertTrue(exit_ev.wait(timeout=3.0), "exit_callback was not triggered")
                # Watchdog clears _UPDATE_IN_PROGRESS automatically once helper exits!
                for _ in range(30):
                    with runtime_config._UPDATE_LOCK:
                        if not runtime_config._UPDATE_IN_PROGRESS:
                            break
                    time.sleep(0.05)
                with runtime_config._UPDATE_LOCK:
                    self.assertFalse(runtime_config._UPDATE_IN_PROGRESS)

                # 6. REAL Windows PowerShell updater execution tests (Happy Swap + Launch-Failure Rollback!)
                ps_exe = runtime_config._find_windows_powershell()
                # 6a. Happy path: new stub writes expected version to DLA_UPDATE_READY_FILE AND stays alive > 1.5s!
                hp_install = root / "ps_happy_install"
                hp_install.mkdir()
                (hp_install / "fake_app.cmd").write_bytes(b"@echo off\r\necho OLD\r\n")
                (hp_install / "_internal").mkdir()
                (hp_install / "_internal" / "ver.txt").write_text("0.2.1", encoding="ascii")
                (hp_install / "desktop_config.json").write_text('{"keep":true}', encoding="utf-8")
                hp_stage = hp_install / ".dla_update_staging_hp"
                hp_payload = hp_stage / "payload"
                (hp_payload / "_internal").mkdir(parents=True)
                (hp_payload / "fake_app.cmd").write_bytes(
                    b'@echo off\r\nif not "%DLA_UPDATE_READY_FILE%"=="" echo 0.2.2>"%DLA_UPDATE_READY_FILE%"\r\nping -n 3 127.0.0.1 >nul\r\n'
                )
                (hp_payload / "_internal" / "ver.txt").write_text("0.2.2", encoding="ascii")
                hp_ps1 = hp_stage / "apply_update.ps1"
                hp_ps1.write_bytes(runtime_config._WINDOWS_UPDATER_PS1.encode("ascii"))
                hp_err = root / "hp_err.log"
                dummy_p = subprocess.Popen([str(PYTHON_EXE), "-c", "import time; time.sleep(0.2)"])
                res_hp = subprocess.run(
                    [
                        ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(hp_ps1),
                        "-TargetPid", str(dummy_p.pid),
                        "-InstallDir", str(hp_install),
                        "-PayloadDir", str(hp_payload),
                        "-StagingRoot", str(hp_stage),
                        "-ErrorLogPath", str(hp_err),
                        "-MutexName", runtime_config._install_dir_mutex_name(hp_install),
                        "-ExpectedVersion", "0.2.2",
                        "-ExeName", "fake_app.cmd",
                        "-ExitWaitSeconds", "10",
                        "-HealthWaitSeconds", "8",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=30,
                )
                dummy_p.wait(timeout=5)
                self.assertEqual(res_hp.returncode, 0, res_hp.stderr.decode("utf-8", "replace"))
                self.assertEqual((hp_install / "_internal" / "ver.txt").read_text(encoding="ascii").strip(), "0.2.2")
                self.assertEqual(json.loads((hp_install / "desktop_config.json").read_text(encoding="utf-8")), {"keep": True})
                self.assertFalse(hp_stage.exists())

                # 6b. Rollback path: new stub writes ready marker AND crashes immediately -> MUST STILL roll back to 0.2.1!
                rb_install = root / "ps_rb_install"
                rb_install.mkdir()
                (rb_install / "fake_app.cmd").write_bytes(b"@echo off\r\nexit /b 0\r\n")
                (rb_install / "_internal").mkdir()
                (rb_install / "_internal" / "ver.txt").write_text("0.2.1", encoding="ascii")
                (rb_install / "desktop_config.json").write_text('{"keep":"yes"}', encoding="utf-8")
                rb_stage = rb_install / ".dla_update_staging_rb"
                rb_payload = rb_stage / "payload"
                (rb_payload / "_internal").mkdir(parents=True)
                (rb_payload / "fake_app.cmd").write_bytes(
                    b'@echo off\r\nif not "%DLA_UPDATE_READY_FILE%"=="" echo 0.2.2>"%DLA_UPDATE_READY_FILE%"\r\nexit /b 1\r\n'
                )
                (rb_payload / "_internal" / "ver.txt").write_text("0.2.2-broken", encoding="ascii")
                rb_ps1 = rb_stage / "apply_update.ps1"
                rb_ps1.write_bytes(runtime_config._WINDOWS_UPDATER_PS1.encode("ascii"))
                rb_err = root / "rb_err.log"
                dummy_p2 = subprocess.Popen([str(PYTHON_EXE), "-c", "import time; time.sleep(0.2)"])
                res_rb = subprocess.run(
                    [
                        ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(rb_ps1),
                        "-TargetPid", str(dummy_p2.pid),
                        "-InstallDir", str(rb_install),
                        "-PayloadDir", str(rb_payload),
                        "-StagingRoot", str(rb_stage),
                        "-ErrorLogPath", str(rb_err),
                        "-MutexName", runtime_config._install_dir_mutex_name(rb_install),
                        "-ExpectedVersion", "0.2.2",
                        "-ExeName", "fake_app.cmd",
                        "-ExitWaitSeconds", "10",
                        "-HealthWaitSeconds", "4",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=30,
                )
                dummy_p2.wait(timeout=5)
                self.assertEqual(res_rb.returncode, 1)
                self.assertEqual((rb_install / "_internal" / "ver.txt").read_text(encoding="ascii").strip(), "0.2.1")
                self.assertEqual(json.loads((rb_install / "desktop_config.json").read_text(encoding="utf-8")), {"keep": "yes"})
                self.assertTrue(rb_err.is_file())
                self.assertIn("verified rollback succeeded", rb_err.read_text(encoding="utf-8"))
                time.sleep(0.35)

            # 7. Mocked macOS DMG download + SHA-256 verification + open returncode handling
            dmg_bytes = b"FAKE_DMG_IMAGE_CONTENT"
            dmg_sha = hashlib.sha256(dmg_bytes).hexdigest()
            dmg_url = f"https://github.com/{runtime_config.DEFAULT_UPDATE_REPO}/releases/download/v0.2.2/DigitalLogicAgent-macOS.dmg"
            fake_mac_check = {
                "ok": True,
                "current_version": "0.2.0",
                "latest_version": "0.2.2",
                "tag_name": "v0.2.2",
                "has_update": True,
                "self_update_asset": {"name": "DigitalLogicAgent-macOS.dmg", "download_url": dmg_url, "digest": f"sha256:{dmg_sha}"},
                "recommended_asset": {"name": "DigitalLogicAgent-macOS.dmg", "download_url": dmg_url, "digest": f"sha256:{dmg_sha}"},
                "assets": [{"name": "SHA256SUMS.txt", "download_url": sums_url}],
            }
            fake_home = root / "mac_home"
            fake_home.mkdir()
            mac_opener = type(
                "_MacOp",
                (),
                {
                    "open": lambda self, req, timeout=10: (
                        _FakeResp(f"{dmg_sha}  DigitalLogicAgent-macOS.dmg\n".encode(), req.full_url)
                        if req.full_url.endswith("SHA256SUMS.txt")
                        else _FakeResp(dmg_bytes, "https://objects.githubusercontent.com/mac.dmg")
                    )
                },
            )()
            with (
                patch.object(runtime_config.platform, "system", return_value="Darwin"),
                patch.object(runtime_config.Path, "home", return_value=fake_home),
                patch.object(runtime_config, "check_stable_update", return_value=fake_mac_check),
                patch.object(runtime_config, "_safe_https_opener", return_value=mac_opener),
                patch.object(runtime_config.subprocess, "run", return_value=type("_R", (), {"returncode": 0})()),
            ):
                res_mac = runtime_config.apply_stable_update(
                    current_version="0.2.0",
                    expected_tag="v0.2.2",
                    user_base_dir=root / "mac_ubd",
                    _frozen_override=True,
                )
            self.assertTrue(res_mac["ok"], res_mac)
            self.assertEqual(res_mac["mode"], "macos_dmg")
            self.assertTrue(res_mac["opened"])
            self.assertTrue(Path(res_mac["saved_path"]).is_file())


class TestDiscreteBoards(unittest.TestCase):
    """R28 De-Specialization: discrete whole-board shortcuts & next_simulation/prim_hints are removed."""

    def setUp(self):
        self.s = app._new_session_fields()

    def test_removed_discrete_board_primitives_and_no_spoon_feeding(self):
        # 1) Removed Exp5-shaped discrete whole-board kinds MUST be rejected without mutating draft_netlist
        for opts in (
            dict(kind="nand_latch"),
            dict(kind="ripple_counter", width=2, direction="up"),
            dict(kind="ring_register", direction="right", seed_bits="1110", with_leds=True),
        ):
            r = app._execute_tool("build_seq_module", opts, self.s)[0]
            self.assertFalse(r.get("ok"), r)
            self.assertFalse(self.s.get("draft_netlist"))

        # 2) Schema exposes ONLY the 3 general CAD modules
        bsm_tool = next(t for t in prompts.TOOLS if t["function"]["name"] == "build_seq_module")
        kind_enum = bsm_tool["function"]["parameters"]["properties"]["kind"]["enum"]
        self.assertEqual(set(kind_enum), {"counter_stage", "display_driver", "frequency_divider"})
        self.assertNotIn("next_simulation", prompts.get_system_prompt())

        # 3) frequency_divider still works as a general parameterized module, with NO spoon-fed next_simulation
        r_div = app._execute_tool("build_seq_module", {"kind": "frequency_divider", "divisor": 2.5, "output": "DIV"}, self.s)[0]
        self.assertTrue(r_div.get("applied"), r_div)
        self.assertNotIn("next_simulation", r_div)

        # 4) archive_subboard MUST NOT inject build_seq_module(...) prim_hints for the next subtask
        s_multi = app._new_session_fields()
        app._sync_task_checklist(
            s_multi,
            "1. 用与非门实现 RS 消抖开关。2. 设计两位异步二进制加法计数器，实现 4 分频。3. 设计四盏流水灯，始终 3 亮 1 暗，右移。",
        )
        rs_nl = {
            "title": "RS 消抖",
            "components": [{"id": "U1A", "chip": "74HC00", "unit": "A"}, {"id": "U1B", "chip": "74HC00", "unit": "B"}],
            "inputs": [{"name": "S_N", "kind": "signal", "default": 1}, {"name": "R_N", "kind": "signal", "default": 0}],
            "outputs": [{"name": "Q", "net": "Q"}, {"name": "Q_N", "net": "Q_N"}],
            "nets": [
                {"name": "S_N", "nodes": ["S_N", "U1A.A"]},
                {"name": "R_N", "nodes": ["R_N", "U1B.B"]},
                {"name": "Q", "nodes": ["U1A.Y", "U1B.A"]},
                {"name": "Q_N", "nodes": ["U1B.Y", "U1A.B"]},
            ],
        }
        r_sim = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": rs_nl,
                "mode": "seq",
                "cycles": 6,
                "reset_cycles": 0,
                "vectors": [{"S_N": s, "R_N": r} for s, r in [(1, 0), (1, 1), (0, 1), (1, 1), (1, 0), (1, 1)]],
                "assertions": [{"type": "output_sequence", "output": "Q", "expected": "001100", "contains": False}],
            },
            s_multi,
        )[0]
        self.assertTrue(r_sim["ok"], r_sim)
        self.assertTrue(app._execute_tool("render_schematic", {}, s_multi)[0]["ok"])
        r_arch = app._execute_tool("archive_subboard", {"title": "子题1", "subtask_id": "sub_1"}, s_multi)[0]
        self.assertTrue(r_arch["ok"], r_arch)
        self.assertNotIn("build_seq_module(", str(r_arch.get("message") or ""))

    def test_r28_verilog_cross_sim_no_spurious_poweron_x_to_1_edge(self):
        import verilog_cross_sim as vcs
        # Reset-free 2-bit async up-counter (U1A.Q_N -> U1B.CLK): t=14ns X->1 on Q_N MUST NOT trigger a fake posedge!
        nl = {
            "title": "无复位两位异步加法计数器",
            "components": [
                {"id": "U1A", "chip": "74HC74", "unit": "A"},
                {"id": "U1B", "chip": "74HC74", "unit": "B"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": "Q0", "net": "Q0"}, {"name": "Q1", "net": "Q1"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
                {"name": "Q0", "nodes": ["U1A.Q"]},
                {"name": "Q0_N", "nodes": ["U1A.Q_N", "U1A.D", "U1B.CLK"]},
                {"name": "Q1", "nodes": ["U1B.Q"]},
                {"name": "Q1_N", "nodes": ["U1B.Q_N", "U1B.D"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N", "U1A.CLR_N", "U1B.PRE_N", "U1B.CLR_N"]},
            ],
        }
        sim = simulator.simulate_netlist(nl, mode="seq", cycles=16, reset_cycles=0)
        self.assertTrue(sim["ok"], sim)
        cv = vcs.run_external_verilog_cross_verify(
            nl,
            cycles=16,
            reset_cycles=0,
            builtin_half_cycle_sequences=sim.get("half_cycle_sequences"),
        )
        if cv.get("status") != "unverified":
            self.assertEqual(cv.get("status"), "verified_match", cv)
            self.assertTrue(cv.get("matches_builtin"), cv)
            self.assertEqual(cv.get("glitch_count"), 0, cv)


class TestPhysicalDivider(unittest.TestCase):
    @staticmethod
    def call(session, tool, **args):
        return app._execute_tool(tool, args, session)[0]

    def build(self, session, divisor, **kwargs):
        return self.call(session, "build_seq_module", kind="frequency_divider", divisor=divisor,
                         auto_sim=False, **kwargs)

    def test_phase_intervals_cover_all_representable_pulses(self):
        import seq_synth
        for period in range(3, 33):
            if period % 2 and period > 16:
                continue
            for high in range(1, period):
                with self.subTest(period=period, high=high):
                    mod, rise, fall, inv = seq_synth._divider_phases(period, high)
                    self.assertEqual(mod, period if period % 2 else period // 2)
                    self.assertTrue(set(rise + fall) <= set(range(mod)))
                    waveform = []
                    f = False
                    for i in range(2 * period):
                        r = i % mod in rise
                        waveform.append(int((r or f) != inv))
                        f = (i + 1) % mod in fall
                        waveform.append(int((r or f) != inv))
                    self.assertEqual(waveform, waveform[:period] * 4)
                    self.assertEqual(sum(waveform), 4 * high)
                    edges = [i for i, level in enumerate(waveform) if level and not waveform[i - 1]]
                    self.assertEqual(len(edges), 4)
                    self.assertEqual([y - x for x, y in zip(edges, edges[1:])], [period] * 3)

    def test_module_wiring_and_waveform_before_formal_acceptance(self):
        for divisor, duty, high in ((1.5, None, 1), (2, 0.25, 1), (2.5, 0.4, 2), (2.5, 0.6, 3),
                                    (3, 0.5, 3), (7.5, None, 7), (16, None, 16)):
            with self.subTest(divisor=divisor, duty=duty):
                session = app._new_session_fields()
                options = {} if duty is None else {"duty_cycle": duty}
                r = self.build(session, divisor, output="DIV", clk_net="PHI", reset_n_net="CLEAR_N", **options)
                self.assertTrue(r.get("applied"), str(r)[:320])
                self.assertNotEqual(session["spec_validated_rev"], session["netlist_rev"])
                netlist = session["draft_netlist"]
                self.assertTrue(simulator.check_erc(netlist)["ok"])
                self.assertEqual(sum(c["chip"] == "74HC161" for c in netlist["components"]), 1)
                self.assertEqual({p["name"] for p in netlist["inputs"]}, {"PHI", "CLEAR_N"})
                wave = simulator.simulate_netlist(netlist, mode="seq", cycles=96, reset_cycles=2)
                bits = wave["half_cycle_sequences"]["DIV"]
                length = int(divisor * 2)
                self.assertEqual(set(bits), {"0", "1"})
                self.assertEqual(bits[:length].count("1"), high)
                for edge in ("01", "10"):
                    at = [i for i in range(1, len(bits)) if bits[i - 1:i + 1] == edge]
                    self.assertEqual({y - x for x, y in zip(at, at[1:])}, {length})
                self.assertNotIn("next_simulation", r)
                fd_assert = {"type": "freq_div", "output": "DIV", "divisor": divisor}
                if duty is not None:
                    fd_assert["duty_cycle"] = duty
                verify = self.call(session, "simulate_netlist", cycles=max(16, 4 * r["modulus"]), reset_cycles=1, assertions=[fd_assert])
                self.assertTrue(verify["ok"], str(verify)[:320])
                self.assertEqual(session["spec_validated_rev"], session["netlist_rev"])
                cv = verify.get("cross_verify") or {}
                if cv.get("status") != "unverified":
                    self.assertEqual(cv.get("status"), "verified_match", str(cv)[:320])
                    self.assertEqual(cv["glitch_count"], 0)

    def test_invalid_and_dry_run_never_mutate_draft(self):
        s = app._new_session_fields()
        for div, opts in [(True, {}), (2.5000001, {}), (8.5, {}), (17, {}), (2.5, {"duty_cycle": 0.5}),
                          (4, {"output": "VCC"}), (3, {"output": "CLK"}), (2, {"chip": "74HC191"}),
                          (4, {"direction": "down"}), (3.5, {"reset_n_net": "CLK"})]:
            with self.subTest(div=div, opts=opts):
                self.assertFalse(self.build(s, div, **opts).get("ok"))
                self.assertFalse(s.get("draft_netlist"))
        trial = self.build(s, 3.5, apply=False)
        self.assertTrue(trial.get("ok"), str(trial)[:320])
        self.assertFalse(s.get("draft_netlist"))
        self.assertTrue(self.build(s, 3.5).get("applied"))
        before = copy.deepcopy(s["draft_netlist"])
        self.assertFalse(self.build(s, 4, output="OUT")["ok"])
        self.assertFalse(self.build(s, 4, output="NEW", base_rev=0)["ok"])
        self.assertEqual(before, s["draft_netlist"])

    def test_plan_to_module_inventory_and_rendering(self):
        s = app._new_session_fields()
        app._sync_task_checklist(s, "使用 74HC161 和辅助器件实现 3.5 分频")
        def plan():
            return self.call(s, "verify_logic", mode="timing_plan", divisor=3.5)["netlist_linkage"]
        suggestion = plan()["suggested_tool"]
        with patch.object(app, "_effective_session_inventory", return_value={"74HC74": 0}):
            self.assertNotIn("suggested_tool", plan())
            self.assertFalse(self.build(s, 3.5)["ok"])
            self.assertFalse(s.get("draft_netlist"))
        self.assertEqual(suggestion["name"], "build_seq_module")
        r = self.call(s, suggestion["name"], **suggestion["arguments"])
        self.assertTrue(r.get("applied"), str(r)[:320])
        self.assertNotIn("suggested_tool", plan())
        self.assertNotIn("next_simulation", r)
        self.assertTrue(
            self.call(
                s,
                "simulate_netlist",
                cycles=max(16, 4 * r["modulus"]),
                reset_cycles=1,
                assertions=[{"type": "freq_div", "output": r["output"], "divisor": 3.5}],
            )["ok"]
        )
        self.assertTrue(self.call(s, "render_schematic")["ok"])
        self.assertTrue(s["artifacts"].get("svg"))


class TestRound27AcceptanceSemantics(unittest.TestCase):
    """R27 T01–T12: Scope isolation, physical bit-weight counter certification, explicit vector contracts,
    controlled bit-order correction, hardware functional-role constraints, and unified delivery gate."""

    def _call(self, sess, name, **kwargs):
        res, _, _ = app._execute_tool(name, kwargs, sess)
        return res

    def _new_sess(self, prompt_text: str):
        sid = "ut_r27_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        app._sync_task_checklist(sess, prompt_text)
        return sess

    def _make_async_2bit_counter(self, *, trigger_pin: str, with_reset: bool = True, title: str = "异步2位计数器") -> dict:
        nets = [
            {"name": "CLK", "nodes": ["CLK", "FFA.CLK"]},
            {"name": "Q0", "nodes": ["FFA.Q"] + (["FFB.CLK"] if trigger_pin == "Q" else [])},
            {"name": "Q0_N", "nodes": ["FFA.Q_N", "FFA.D"] + (["FFB.CLK"] if trigger_pin == "Q_N" else [])},
            {"name": "Q1", "nodes": ["FFB.Q"]},
            {"name": "Q1_N", "nodes": ["FFB.Q_N", "FFB.D"]},
        ]
        inputs = [{"name": "CLK", "kind": "clock", "default": 0}]
        if with_reset:
            inputs.append({"name": "RST_N", "kind": "reset_n", "default": 1})
            nets.append({"name": "RST_N", "nodes": ["RST_N", "FFA.CLR_N", "FFB.CLR_N"]})
            nets.append({"name": "VCC", "nodes": ["VCC", "FFA.PRE_N", "FFB.PRE_N"]})
        else:
            nets.append({"name": "VCC", "nodes": ["VCC", "FFA.PRE_N", "FFB.PRE_N", "FFA.CLR_N", "FFB.CLR_N"]})
        return {
            "title": title,
            "components": [
                {"id": "FFA", "chip": "74HC74", "unit": "A"},
                {"id": "FFB", "chip": "74HC74", "unit": "B"},
            ],
            "inputs": inputs,
            "outputs": [{"name": "Q0", "net": "Q0"}, {"name": "Q1", "net": "Q1"}],
            "nets": nets,
        }

    def _exp5_prompt(self) -> str:
        return next(t for t in prompts.LAB_TEMPLATES if t["id"] == "exp5")["summary"]

    def _make_nand_rs(self, chip: str = "74HC00") -> dict:
        nets = [
            {"name": "S_N", "nodes": ["S_N", "U1A.A"]},
            {"name": "R_N", "nodes": ["R_N", "U1B.B"]},
            {"name": "Q", "nodes": ["U1A.Y", "U1B.A"]},
            {"name": "Q_N", "nodes": ["U1B.Y", "U1A.B"]},
        ]
        comps = [
            {"id": "U1A", "chip": chip, "unit": "A"},
            {"id": "U1B", "chip": chip, "unit": "B"},
        ]
        if chip in ("74HC01", "74HC03"):
            comps.extend([
                {"id": "RP1", "chip": "PULLUP", "unit": "A"},
                {"id": "RP2", "chip": "PULLUP", "unit": "A"},
            ])
            nets[2]["nodes"].append("RP1.OUT")
            nets[3]["nodes"].append("RP2.OUT")
        return {
            "title": f"{chip} RS 消抖动开关",
            "components": comps,
            "inputs": [
                {"name": "S_N", "kind": "signal", "default": 1},
                {"name": "R_N", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Q", "net": "Q"}, {"name": "Q_N", "net": "Q_N"}],
            "nets": nets,
        }

    def _make_async_nbit_counter(self, width: int, *, trigger_pin: str = "Q_N", title: str = "异步多位计数器") -> dict:
        units = ["A", "B"]
        comps = []
        nets = [{"name": "CLK", "nodes": ["CLK", "U1A.CLK"]}]
        rst_nodes = ["RST_N"]
        vcc_nodes = ["VCC"]
        outputs = []
        ff_ids = []
        for i in range(width):
            fid = f"U{(i // 2) + 1}{units[i % 2]}"
            ff_ids.append(fid)
            comps.append({"id": fid, "chip": "74HC74", "unit": units[i % 2]})
            rst_nodes.append(f"{fid}.CLR_N")
            vcc_nodes.append(f"{fid}.PRE_N")
            outputs.append({"name": f"Q{i}", "net": f"Q{i}"})
        for i, fid in enumerate(ff_ids):
            q_nodes = [f"{fid}.Q"]
            qn_nodes = [f"{fid}.Q_N", f"{fid}.D"]
            if i + 1 < width:
                (q_nodes if trigger_pin == "Q" else qn_nodes).append(f"{ff_ids[i + 1]}.CLK")
            nets.append({"name": f"Q{i}", "nodes": q_nodes})
            nets.append({"name": f"Q{i}_N", "nodes": qn_nodes})
        nets.append({"name": "RST_N", "nodes": rst_nodes})
        nets.append({"name": "VCC", "nodes": vcc_nodes})
        return {
            "title": title,
            "components": comps,
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": outputs,
            "nets": nets,
        }

    def _make_4led_ring_right(self, seed: str = "1110", title: str = "四盏3亮1暗右移流水灯") -> dict:
        ff_defs = [("U1A", "A"), ("U1B", "B"), ("U2A", "A"), ("U2B", "B")]
        comps = [{"id": fid, "chip": "74HC74", "unit": u} for fid, u in ff_defs]
        clk_nodes = ["CLK"]
        rst_nodes = ["RST_N"]
        vcc_nodes = ["VCC"]
        gnd_nodes = ["GND"]
        nets = []
        outputs = []
        for i, (fid, _) in enumerate(ff_defs):
            clk_nodes.append(f"{fid}.CLK")
            if seed[i] == "1":
                rst_nodes.append(f"{fid}.PRE_N")
                vcc_nodes.append(f"{fid}.CLR_N")
            else:
                rst_nodes.append(f"{fid}.CLR_N")
                vcc_nodes.append(f"{fid}.PRE_N")
            next_fid = ff_defs[(i + 1) % 4][0]
            res_id = f"R{i + 1}"
            led_id = f"LED{i + 1}"
            comps.append({"id": res_id, "chip": "RES", "unit": "A", "value": "470Ω"})
            comps.append({"id": led_id, "chip": "LED", "unit": "A"})
            nets.append({"name": f"L{i}", "nodes": [f"{fid}.Q", f"{next_fid}.D", f"{res_id}.P1"]})
            nets.append({"name": f"L{i}_A", "nodes": [f"{res_id}.P2", f"{led_id}.A"]})
            gnd_nodes.append(f"{led_id}.K")
            outputs.append({"name": f"L{i}", "net": f"L{i}"})
        nets.extend([
            {"name": "CLK", "nodes": clk_nodes},
            {"name": "RST_N", "nodes": rst_nodes},
            {"name": "VCC", "nodes": vcc_nodes},
            {"name": "GND", "nodes": gnd_nodes},
        ])
        return {
            "title": title,
            "components": comps,
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": outputs,
            "nets": nets,
        }

    def test_t01_replay_exp5_r34_to_r39_clears_model_bit_order_obligations(self):
        sess = self._new_sess(self._exp5_prompt())
        # Archive valid sub_1 first (hand-wired NAND RS latch, no discrete primitive shortcut)
        rs_nl = self._make_nand_rs("74HC00")
        self.assertTrue(
            self._call(
                sess,
                "simulate_netlist",
                netlist=rs_nl,
                mode="seq",
                cycles=6,
                reset_cycles=0,
                vectors=[{"S_N": s, "R_N": r} for s, r in [(1, 0), (1, 1), (0, 1), (1, 1), (1, 0), (1, 1)]],
                assertions=[{"type": "output_sequence", "output": "Q", "expected": "001100", "contains": False}],
            )["ok"]
        )
        self.assertTrue(self._call(sess, "render_schematic")["ok"])
        self.assertTrue(self._call(sess, "archive_subboard", title="子题1：RS消抖", subtask_id="sub_1")["ok"])
        self.assertEqual(sess["active_subtask_id"], "sub_2")

        # Subtask 2: hand-wired 2-bit async up-counter (FFA=Q0, FFB=Q1)
        up_nl = self._make_async_2bit_counter(trigger_pin="Q_N", title="子题2：两位异步加法计数器")
        r34 = self._call(
            sess,
            "simulate_netlist",
            netlist=up_nl,
            cycles=9,
            reset_cycles=1,
            assertions=[
                {"type": "freq_div", "output": "Q0", "divisor": 2},
                {"type": "freq_div", "output": "Q1", "divisor": 4},
                {"type": "state_sequence", "expected": ["00", "01", "10", "11"]},
            ],
        )
        self.assertFalse(r34["ok"])
        self.assertEqual(sess["session_failed_obligations"][0]["source"], "model")
        self.assertEqual(sess["session_failed_obligations"][0]["subtask_id"], "sub_2")

        r36 = self._call(
            sess,
            "simulate_netlist",
            cycles=9,
            reset_cycles=1,
            assertions=[
                {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "01", "10", "11"], "cycle": True},
            ],
        )
        self.assertFalse(r36["ok"])
        self.assertEqual(len(sess["session_failed_obligations"]), 2)
        self.assertTrue(all(o["source"] == "model" for o in sess["session_failed_obligations"]))

        # R37: fix output_vector_sequence only -> 1 obligation (state_sequence) left
        r37 = self._call(
            sess,
            "simulate_netlist",
            cycles=9,
            reset_cycles=1,
            assertions=[
                {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "10", "01", "11"], "cycle": True},
            ],
        )
        self.assertFalse(r37["ok"])
        self.assertEqual(len(sess["session_failed_obligations"]), 1)
        self.assertEqual(sess["session_failed_obligations"][0]["type"], "state_sequence")

        # R38: fix both -> SPEC_PASS, 2 controlled corrections recorded, counter_dir:up + freq_div:4 + req_dev:74HC74 verified!
        r38 = self._call(
            sess,
            "simulate_netlist",
            cycles=9,
            reset_cycles=1,
            assertions=[
                {"type": "freq_div", "output": "Q0", "divisor": 2},
                {"type": "freq_div", "output": "Q1", "divisor": 4},
                {"type": "state_sequence", "expected": ["00", "10", "01", "11"]},
                {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "10", "01", "11"], "cycle": True},
            ],
        )
        self.assertTrue(r38["ok"], r38)
        self.assertEqual(sess["session_failed_obligations"], [])
        self.assertEqual(len(sess.get("model_assertion_corrections") or []), 2)

        # R39: render & archive sub_2 MUST succeed with ALL requirements verified!
        r39 = self._call(sess, "render_schematic")
        self.assertTrue(r39["ok"], r39)
        self.assertTrue(r39.get("requirements_verified"), r39)
        r_arch2 = self._call(sess, "archive_subboard", title="子题2：异步加法4分频", subtask_id="sub_2")
        self.assertTrue(r_arch2["ok"], r_arch2)
        sub2 = next(s for s in app._get_session_subtasks(sess) if s["id"] == "sub_2")
        self.assertIn("counter_dir:up", sub2.get("verified_requirement_ids") or [])
        self.assertIn("freq_div:4", sub2.get("verified_requirement_ids") or [])

    def test_t02_equivalent_lsb_and_msb_first_vectors_certify_up_counter(self):
        up_nl = self._make_async_2bit_counter(trigger_pin="Q_N")
        for outs, exp in (
            (["Q0", "Q1"], ["00", "10", "01", "11"]),
            (["Q1", "Q0"], ["00", "01", "10", "11"]),
        ):
            with self.subTest(outs=outs):
                sess = self._new_sess("用 74HC74 双 D 触发器构成两位异步二进制加法计数器，实现 4 分频")
                r = self._call(
                    sess,
                    "simulate_netlist",
                    netlist=up_nl,
                    cycles=12,
                    reset_cycles=1,
                    assertions=[
                        {"type": "freq_div", "output": "Q1", "divisor": 4},
                        {"type": "output_vector_sequence", "outputs": outs, "expected": exp, "cycle": True},
                    ],
                )
                self.assertTrue(r["ok"], r)
                st = app._evaluate_requirement_states(sess, up_nl, sess["last_sim"])
                self.assertIn("加法计数方向", st["verified"], st)
                self.assertIn("4 分频", st["verified"], st)

        # freq_div alone MUST leave counter_dir:up UNVERIFIED
        sess_fd = self._new_sess("用 74HC74 双 D 触发器构成两位异步二进制加法计数器，实现 4 分频")
        self._call(
            sess_fd,
            "simulate_netlist",
            netlist=up_nl,
            cycles=12,
            reset_cycles=1,
            assertions=[{"type": "freq_div", "output": "Q1", "divisor": 4}],
        )
        st_fd = app._evaluate_requirement_states(sess_fd, up_nl, sess_fd["last_sim"])
        self.assertIn("加法计数方向", st_fd["unverified"], st_fd)

    def test_t03_down_counter_cannot_masquerade_as_up_via_swapped_ports(self):
        down_nl = self._make_async_2bit_counter(trigger_pin="Q")
        for outs, exp in (
            (["Q0", "Q1"], ["00", "10", "01", "11"]),
            (["Q1", "Q0"], ["00", "01", "10", "11"]),
        ):
            with self.subTest(outs=outs):
                sess = self._new_sess("用 74HC74 构成两位异步二进制加法计数器，实现 4 分频")
                r = self._call(
                    sess,
                    "simulate_netlist",
                    netlist=down_nl,
                    cycles=12,
                    reset_cycles=1,
                    assertions=[{"type": "output_vector_sequence", "outputs": outs, "expected": exp, "cycle": True}],
                )
                self.assertFalse(r["ok"], r)
                st = app._evaluate_requirement_states(sess, down_nl, sess["last_sim"])
                self.assertTrue(any(c.get("id") == "counter_dir:up" for c in st["contradicted"]), st)

    def test_t04_explicit_user_vector_contract_is_immutable_requirement(self):
        sess = self._new_sess("按 Q0、Q1 从左到右，输出序列必须为 00→01→10→11 循环")
        ext = (sess.get("task_requirements") or {}).get("extracted_requirements") or []
        vec_reqs = [r for r in ext if r.get("kind") == "output_vector_sequence"]
        self.assertTrue(vec_reqs, ext)
        self.assertEqual(vec_reqs[0]["params"]["outputs"], ["Q0", "Q1"])
        self.assertEqual(vec_reqs[0]["params"]["expected"], ["00", "01", "10", "11"])

        up_nl = self._make_async_2bit_counter(trigger_pin="Q_N")
        a_user = {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "01", "10", "11"], "cycle": True}
        self.assertEqual(app._classify_assertion_source(a_user, sess, up_nl), "requirement")

        r1 = self._call(sess, "simulate_netlist", netlist=up_nl, cycles=12, reset_cycles=1, assertions=[a_user])
        self.assertFalse(r1["ok"])
        self.assertEqual(sess["session_failed_obligations"][0]["source"], "requirement")

        # Rewriting to 00->10->01->11 MUST NOT clear the user's explicit vector requirement!
        r2 = self._call(
            sess,
            "simulate_netlist",
            cycles=12,
            reset_cycles=1,
            assertions=[{"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "10", "01", "11"], "cycle": True}],
        )
        self.assertFalse(r2["ok"], r2)
        self.assertTrue(bool(sess["session_failed_obligations"]))
        self.assertEqual(sess.get("model_assertion_corrections") or [], [])

    def test_t05_default_cycle_true_normalizes_without_duplicate_obligation(self):
        a_omit = {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "01", "10", "11"]}
        a_expl = {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "01", "10", "11"], "cycle": True}
        self.assertEqual(app._canonical_assertion_sig(a_omit), app._canonical_assertion_sig(a_expl))

        s_omit = {"type": "state_sequence", "expected": ["00", "01", "10", "11"]}
        s_expl = {"type": "state_sequence", "expected": ["00", "01", "10", "11"], "cycle": True}
        self.assertEqual(app._canonical_assertion_sig(s_omit), app._canonical_assertion_sig(s_expl))

        sess = self._new_sess("用 74HC74 实现两位异步加法计数器，4 分频")
        up_nl = self._make_async_2bit_counter(trigger_pin="Q_N")
        self._call(sess, "simulate_netlist", netlist=up_nl, cycles=9, reset_cycles=1, assertions=[a_expl])
        self._call(sess, "simulate_netlist", cycles=9, reset_cycles=1, assertions=[a_omit])
        self.assertEqual(len(sess["session_failed_obligations"]), 1)

    def test_t06_weakened_or_non_permutation_corrections_rejected(self):
        sess = self._new_sess("1. RS 消抖。2. 用 74HC74 实现两位异步加法计数器，4 分频。")
        sess["active_subtask_id"] = "sub_2"
        up_nl = self._make_async_2bit_counter(trigger_pin="Q_N")
        orig = {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "01", "10", "11"], "cycle": True, "sampling": "contiguous", "contains": False}
        ob = {"type": "output_vector_sequence", "source": "model", "subtask_id": "sub_2", "assertion": orig}
        bad_cands = [
            {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "10", "01", "11"], "cycle": False, "sampling": "contiguous", "contains": False},
            {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "10", "01", "11"], "cycle": True, "sampling": "filtered", "contains": False},
            {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "10", "01", "11"], "cycle": True, "sampling": "contiguous", "contains": True},
            {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "XX", "01", "11"], "cycle": True, "sampling": "contiguous", "contains": False},
            {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "00", "11", "11"], "cycle": True, "sampling": "contiguous", "contains": False},
        ]
        self.assertFalse(app._is_valid_bit_order_permutation(["00", "01", "10", "11"], ["00", "11", "10", "01"], orig_cyclic=True, cand_cyclic=True))
        # P2-4 positive control: valid equal-length column permutation MUST pass!
        good_cand = {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "10", "01", "11"], "cycle": True, "sampling": "contiguous", "contains": False}
        self.assertIsNotNone(
            app._find_valid_model_correction(ob, [good_cand], sess=sess, elec_fp="fp_t06", spec_check=None, draft=up_nl),
        )
        for bad in bad_cands:
            with self.subTest(bad=bad):
                self.assertIsNone(
                    app._find_valid_model_correction(ob, [bad], sess=sess, elec_fp="fp_t06", spec_check=None, draft=up_nl),
                )

    def test_t07_74hc74_posing_as_nand_rs_latch_blocked_at_archive_and_final(self):
        sess = self._new_sess(self._exp5_prompt())
        fake_ff = {
            "title": "子题1：74HC74 消抖动开关",
            "components": [{"id": "FF", "chip": "74HC74", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "SW", "kind": "signal", "default": 0}],
            "outputs": [{"name": "Q", "net": "Q"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "FF.CLK"]},
                {"name": "SW", "nodes": ["SW", "FF.D"]},
                {"name": "VCC", "nodes": ["VCC", "FF.PRE_N", "FF.CLR_N"]},
                {"name": "Q", "nodes": ["FF.Q"]},
            ],
        }
        r_sim = self._call(sess, "simulate_netlist", netlist=fake_ff, cycles=4, reset_cycles=0, assertions=[{"type": "output_sequence", "output": "Q", "expected": "0"}])
        self.assertTrue(r_sim["ok"], r_sim)
        r_ren = self._call(sess, "render_schematic")
        self.assertTrue(r_ren["ok"], r_ren)
        self.assertFalse(r_ren.get("requirements_verified"))
        r_arch = self._call(sess, "archive_subboard", title="子题1：74HC74 消抖", subtask_id="sub_1")
        self.assertFalse(r_arch["ok"])
        self.assertEqual(r_arch.get("code"), "REQUIREMENT_UNVERIFIED")
        self.assertIn("BOARD_NOT_EMPTY", r_arch.get("hint") or "")
        # Final gate must also refuse completion
        fg = app._evaluate_delivery_gate(sess, mode="final")
        self.assertFalse(fg["delivery_complete"])

    def test_t08_idle_required_device_fails_participation_check(self):
        sess = self._new_sess("使用 74HC161 设计 4 分频电路")
        # 74HC161 is present but completely disconnected from output OUT (driven by 74HC74 instead)
        nl_idle = {
            "title": "闲置 161 冒充",
            "components": [
                {"id": "FF", "chip": "74HC74", "unit": "A"},
                {"id": "U1", "chip": "74HC161", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": [{"name": "OUT", "net": "OUT"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "FF.CLK", "U1.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "FF.CLR_N", "U1.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "FF.PRE_N", "U1.PRE_N" if False else "U1.LD_N", "U1.ENP", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "OUT", "nodes": ["FF.Q"]},
                {"name": "FF_QN", "nodes": ["FF.Q_N", "FF.D"]},
            ],
        }
        self._call(sess, "simulate_netlist", netlist=nl_idle, cycles=8, reset_cycles=1)
        st = app._evaluate_requirement_states(sess, nl_idle, sess["last_sim"])
        self.assertTrue(any(it["id"].startswith("req_dev:74HC161") and it["state"] == "UNVERIFIED" for it in st["items"]), st)
        fg = app._evaluate_delivery_gate(sess, mode="archive")
        self.assertEqual(fg["block_code"], "REQUIREMENT_UNVERIFIED")

    def test_t09_valid_74hc00_and_74hc03_nand_rs_latch_pass(self):
        for chip in ("74HC00", "74HC03"):
            with self.subTest(chip=chip):
                sess = self._new_sess("1. 与非门构成基本 RS 触发器，构成消抖动开关。2. 用 74HC74 构成两位异步二进制加法计数器。")
                nl = self._make_nand_rs(chip)
                r_s = self._call(
                    sess,
                    "simulate_netlist",
                    netlist=nl,
                    mode="seq",
                    cycles=6,
                    reset_cycles=0,
                    vectors=[{"S_N": s, "R_N": r} for s, r in [(1, 0), (1, 1), (0, 1), (1, 1), (1, 0), (1, 1)]],
                    assertions=[{"type": "output_sequence", "output": "Q", "expected": "001100", "contains": False}],
                )
                self.assertTrue(r_s["ok"], r_s)
                self.assertTrue(self._call(sess, "render_schematic")["ok"])
                r_a = self._call(sess, "archive_subboard", title=f"{chip} RS", subtask_id="sub_1")
                self.assertTrue(r_a["ok"], r_a)

    def test_t10_full_three_board_exp5_handwired_chain_passes_final_gate(self):
        sess = self._new_sess(self._exp5_prompt())
        boards = [
            (
                self._make_nand_rs("74HC00"),
                {
                    "mode": "seq",
                    "cycles": 6,
                    "reset_cycles": 0,
                    "vectors": [{"S_N": s, "R_N": r} for s, r in [(1, 0), (1, 1), (0, 1), (1, 1), (1, 0), (1, 1)]],
                    "assertions": [{"type": "output_sequence", "output": "Q", "expected": "001100", "contains": False}],
                },
                "子题1：RS消抖",
                "sub_1",
            ),
            (
                self._make_async_2bit_counter(trigger_pin="Q_N", title="子题2：异步加法4分频"),
                {
                    "cycles": 16,
                    "reset_cycles": 1,
                    "assertions": [
                        {"type": "output_vector_sequence", "outputs": ["Q1", "Q0"], "expected": ["00", "01", "10", "11"], "cycle": True},
                        {"type": "freq_div", "output": "Q1", "divisor": 4},
                    ],
                },
                "子题2：异步加法4分频",
                "sub_2",
            ),
            (
                self._make_4led_ring_right("1110", title="子题3：3亮1暗右移流水灯"),
                {
                    "cycles": 16,
                    "reset_cycles": 1,
                    "assertions": [
                        {"type": "output_vector_sequence", "outputs": ["L0", "L1", "L2", "L3"], "expected": ["1110", "0111", "1011", "1101"], "cycle": True},
                    ],
                },
                "子题3：3亮1暗右移流水灯",
                "sub_3",
            ),
        ]
        for nl, sim_kw, title, sid in boards:
            rs = self._call(sess, "simulate_netlist", netlist=nl, **sim_kw)
            self.assertTrue(rs["ok"], rs)
            if sid == "sub_3":
                pol = app._get_led_active_polarities(sess["draft_netlist"])
                self.assertEqual([pol[f"L{j}"] for j in range(4)], [1] * 4)
            rr = self._call(sess, "render_schematic")
            self.assertTrue(rr["ok"], rr)
            self.assertTrue(rr.get("requirements_verified"), rr)
            ra = self._call(sess, "archive_subboard", title=title, subtask_id=sid)
            self.assertTrue(ra["ok"], ra)
        fg = app._evaluate_delivery_gate(sess, mode="final")
        self.assertTrue(fg["delivery_complete"], fg)

    def test_t11_multi_subtask_isolation_identical_fp_and_followup_clarification(self):
        sess = self._new_sess("1. 用 74HC74 构成两位异步加法计数器，4 分频。2. 用 74HC74 构成两位异步加法计数器，4 分频。")
        app._sync_task_checklist(sess, "另外所有电路都要求自启动")
        scope1 = app._resolve_requirement_scope(sess, frozen_subtask_id="sub_1")
        self.assertIn("self_start", {r["kind"] for r in scope1["effective_requirements"]})
        up_nl = self._make_async_2bit_counter(trigger_pin="Q_N")
        for sid_x in ("sub_1", "sub_2"):
            rs = self._call(
                sess,
                "simulate_netlist",
                netlist=up_nl,
                cycles=12,
                reset_cycles=1,
                check_self_start=True,
                assertions=[
                    {"type": "freq_div", "output": "Q1", "divisor": 4},
                    {"type": "output_vector_sequence", "outputs": ["Q1", "Q0"], "expected": ["00", "01", "10", "11"], "cycle": True},
                    {"type": "self_start", "expected": True},
                ],
            )
            self.assertTrue(rs["ok"], rs)
            self.assertTrue(self._call(sess, "render_schematic")["ok"])
            ra = self._call(sess, "archive_subboard", title=f"板 {sid_x}", subtask_id=sid_x)
            self.assertTrue(ra["ok"], ra)
        self.assertEqual(len(sess["completed_boards"]), 2)

    def test_t12_unarchived_last_board_and_legacy_empty_verified_ids_blocked(self):
        # 12a: Legacy resumed session with status='completed' and verified_requirement_ids=[]
        sess_leg = self._new_sess(self._exp5_prompt())
        for st in app._get_session_subtasks(sess_leg):
            st["status"] = "completed"
            st["verified_requirement_ids"] = []
        fg_leg = app._evaluate_delivery_gate(sess_leg, mode="final")
        self.assertFalse(fg_leg["delivery_complete"])
        self.assertEqual(fg_leg["block_code"], "REQUIREMENT_UNVERIFIED")
        self.assertTrue(bool(fg_leg["incomplete_legacy_subtasks"]))

        # 12b: Last board rendered without verifying mandatory requirements
        sess_last = self._new_sess("1. 与非门构成基本 RS 触发器，构成消抖动开关。2. 用 74HC74 构成两位异步二进制加法计数器，实现 4 分频。")
        self.assertTrue(
            self._call(
                sess_last,
                "simulate_netlist",
                netlist=self._make_nand_rs("74HC00"),
                mode="seq",
                cycles=6,
                reset_cycles=0,
                vectors=[{"S_N": s, "R_N": r} for s, r in [(1, 0), (1, 1), (0, 1), (1, 1), (1, 0), (1, 1)]],
                assertions=[{"type": "output_sequence", "output": "Q", "expected": "001100", "contains": False}],
            )["ok"]
        )
        self._call(sess_last, "render_schematic")
        self.assertTrue(self._call(sess_last, "archive_subboard", title="sub1", subtask_id="sub_1")["ok"])
        up_nl = self._make_async_2bit_counter(trigger_pin="Q_N")
        self._call(sess_last, "simulate_netlist", netlist=up_nl, cycles=12, reset_cycles=1, assertions=[{"type": "freq_div", "output": "Q1", "divisor": 4}])
        self._call(sess_last, "render_schematic")
        fg_last = app._evaluate_delivery_gate(sess_last, mode="final")
        self.assertFalse(fg_last["delivery_complete"])
        self.assertEqual(fg_last["block_code"], "REQUIREMENT_UNVERIFIED")

    # ---- Codex R27 Red-Team Counterexample Regressions (P0-01..P0-07, P1-01..P1-07) ----

    def test_codex_p0_01_sim_only_cannot_archive_or_complete(self):
        sess = self._new_sess("用与非门构成基本 RS 触发器，构成消抖动开关")
        nl = self._make_nand_rs("74HC00")
        r_ren = self._call(sess, "render_schematic", netlist=nl)
        self.assertTrue(r_ren["ok"], r_ren)
        self.assertFalse(r_ren.get("requirements_verified"))
        r_arch = self._call(sess, "archive_subboard", title="RS 仅渲染")
        self.assertFalse(r_arch["ok"], r_arch)
        self.assertEqual(r_arch.get("code"), "SPEC_PASS_REQUIRED")
        self.assertFalse(app._evaluate_delivery_gate(sess, mode="final")["delivery_complete"])

    def test_codex_p0_02_optional_subtask_and_forged_history_blocked(self):
        # Optional subtask cannot satisfy required subtask
        sess_opt = self._new_sess("1. 设计8分频电路。2. （选做）设计4分频电路。")
        rb = self._call(sess_opt, "build_seq_module", kind="frequency_divider", divisor=4, output="OUT")
        self.assertTrue(rb.get("applied"), rb)
        self._call(sess_opt, "simulate_netlist", cycles=16, reset_cycles=1, assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}])
        r_ren = self._call(sess_opt, "render_schematic")
        self.assertTrue(r_ren["ok"], r_ren)
        sess_opt["draft_netlist"]["title"] = "子题2：4分频"
        fg_opt = app._evaluate_delivery_gate(sess_opt, mode="final")
        self.assertFalse(fg_opt["delivery_complete"], fg_opt)

        # Forged verified_requirement_ids with SIM_ONLY / mismatched board MUST fail
        sess_fg = self._new_sess(self._exp5_prompt())
        for idx, st in enumerate(app._get_session_subtasks(sess_fg), 1):
            st["status"] = "completed"
            st["board_id"] = f"board_{idx}"
            st["verified_requirement_ids"] = [r["id"] for r in (st.get("requirements") or [])]
        sess_fg["completed_boards"] = [
            {"board_id": "board_1", "subtask_id": "sub_1", "tier": "SIM_ONLY", "svg": "<svg/>", "elec_fp": "x"}
        ]
        fg_forg = app._evaluate_delivery_gate(sess_fg, mode="final")
        self.assertFalse(fg_forg["delivery_complete"], fg_forg)
        self.assertEqual(fg_forg["block_code"], "REQUIREMENT_UNVERIFIED")

    def test_codex_p0_03_and_p1_06_multiline_exact_period_state_vs_output_and_hash_id(self):
        # Multiline vector contract stays 'requirement'
        sess_ml = self._new_sess("按 Q0、Q1 输出：\n00→01→10→11 循环")
        up_nl = self._make_async_2bit_counter(trigger_pin="Q_N")
        a_ml = {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "01", "10", "11"], "cycle": True}
        self.assertEqual(app._classify_assertion_source(a_ml, sess_ml, up_nl), "requirement")

        # 4-state cycle MUST NOT satisfy 3-state cyclic vector contract
        sess_3 = self._new_sess("按 Q1、Q0 输出 00→01→10 循环")
        self._call(
            sess_3,
            "simulate_netlist",
            netlist=up_nl,
            cycles=12,
            reset_cycles=1,
            assertions=[{"type": "output_vector_sequence", "outputs": ["Q1", "Q0"], "expected": ["00", "01", "10", "11"], "cycle": True}],
        )
        st3 = app._evaluate_requirement_states(sess_3, up_nl, sess_3["last_sim"])
        self.assertFalse(any(it["kind"] == "output_vector_sequence" and it["state"] == "VERIFIED" for it in st3["items"]), st3)

        # Single output + 2-bit internal state_sequence MUST NOT satisfy output_vector_sequence
        sess_1o = self._new_sess("输出必须为 00→10→01→11 循环")
        nl_1o = self._make_async_2bit_counter(trigger_pin="Q_N")
        nl_1o["outputs"] = [{"name": "Y", "net": "Q0"}]
        self._call(
            sess_1o,
            "simulate_netlist",
            netlist=nl_1o,
            cycles=12,
            reset_cycles=1,
            assertions=[{"type": "state_sequence", "expected": ["00", "10", "01", "11"], "cycle": True}],
        )
        st1o = app._evaluate_requirement_states(sess_1o, nl_1o, sess_1o["last_sim"])
        self.assertFalse(any(it["kind"] == "output_vector_sequence" and it["state"] == "VERIFIED" for it in st1o["items"]), st1o)

        # Internal state-transition prose MUST NOT be mis-extracted as output vector contract
        ext_st = app._extract_general_requirements("状态按 00→01→10→11 跳转，输出 Y 仅在 11 时为 1")
        self.assertFalse(any(r.get("kind") == "output_vector_sequence" for r in ext_st), ext_st)

        # Negated '不循环' -> cyclic=False; long sequences sharing 8-state prefix get distinct IDs
        ext_nc = app._extract_required_vector_sequences("按 Q0、Q1 输出 00→01→10→11 不循环")
        self.assertTrue(ext_nc and ext_nc[0]["params"]["cyclic"] is False, ext_nc)
        seq_a = "→".join(["00", "01", "10", "11", "00", "01", "10", "11", "00"])
        seq_b = "→".join(["00", "01", "10", "11", "00", "01", "10", "11", "11"])
        ea = app._extract_required_vector_sequences(f"输出向量 {seq_a} 循环")
        eb = app._extract_required_vector_sequences(f"输出向量 {seq_b} 循环")
        self.assertNotEqual(ea[0]["id"], eb[0]["id"])

    def test_codex_p0_04_and_p1_04_3bit_partial_slice_mod5_161_and_qn_polarity(self):
        # 3-bit async counter with FFB.Q -> FFC.CLK reversed MUST FAIL even if low 2 bits pass
        nl_3b = {
            "title": "3位高位接反计数器",
            "components": [
                {"id": "FFA", "chip": "74HC74", "unit": "A"},
                {"id": "FFB", "chip": "74HC74", "unit": "B"},
                {"id": "FFC", "chip": "74HC74", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": [{"name": "Q0", "net": "Q0"}, {"name": "Q1", "net": "Q1"}, {"name": "Q2", "net": "Q2"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "FFA.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "FFA.CLR_N", "FFB.CLR_N", "FFC.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "FFA.PRE_N", "FFB.PRE_N", "FFC.PRE_N"]},
                {"name": "Q0", "nodes": ["FFA.Q"]},
                {"name": "Q0_N", "nodes": ["FFA.Q_N", "FFA.D", "FFB.CLK"]},
                {"name": "Q1", "nodes": ["FFB.Q", "FFC.CLK"]},
                {"name": "Q1_N", "nodes": ["FFB.Q_N", "FFB.D"]},
                {"name": "Q2", "nodes": ["FFC.Q"]},
                {"name": "Q2_N", "nodes": ["FFC.Q_N", "FFC.D"]},
            ],
        }
        sess_3b = self._new_sess("用 74HC74 构成三位异步二进制加法计数器")
        sess_3b["inventory_overrides"] = {"74HC74": 3}
        r_3b = self._call(
            sess_3b,
            "simulate_netlist",
            netlist=nl_3b,
            cycles=16,
            reset_cycles=1,
            assertions=[{"type": "output_vector_sequence", "outputs": ["Q1", "Q0"], "expected": ["00", "01", "10", "11"], "cycle": True}],
        )
        self.assertFalse(r_3b["ok"], r_3b)
        st_3b = app._evaluate_requirement_states(sess_3b, nl_3b, sess_3b["last_sim"])
        self.assertTrue(any(c.get("id") == "counter_dir:up" for c in st_3b["contradicted"]), st_3b)

        # Mod-5 74HC161 up-counter MUST verify counter_dir:up (not forced to 16 states!)
        sess_m5 = self._new_sess("用 74HC161 构成模 5 加法计数器")
        rm5 = self._call(sess_m5, "build_seq_module", kind="counter_stage", id="U1", chip="74HC161", modulus=5, direction="up")
        self.assertTrue(rm5.get("applied"), rm5)
        self._call(
            sess_m5,
            "patch_netlist",
            add_outputs=[{"name": f"Q{i}", "net": f"U1_Q{i}"} for i in range(4)],
        )
        rs_m5 = self._call(
            sess_m5,
            "simulate_netlist",
            cycles=16,
            reset_cycles=1,
            assertions=[
                {"type": "period", "expected": 5},
                {"type": "output_vector_sequence", "outputs": ["Q3", "Q2", "Q1", "Q0"], "expected": ["0000", "0001", "0010", "0011", "0100"], "cycle": True},
            ],
        )
        self.assertTrue(rs_m5["ok"], rs_m5)
        st_m5 = app._evaluate_requirement_states(sess_m5, sess_m5["draft_netlist"], sess_m5["last_sim"])
        self.assertIn("加法计数方向", st_m5["verified"], st_m5)

        # Q_N-output 74HC74 up-counter (FFA.Q->FFB.CLK with outputs on Q_N) passes with internal state_sequence!
        nl_qn = {
            "title": "QN 输出加法计数器",
            "components": [{"id": "FFA", "chip": "74HC74", "unit": "A"}, {"id": "FFB", "chip": "74HC74", "unit": "B"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": [{"name": "N0", "net": "N0"}, {"name": "N1", "net": "N1"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "FFA.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "FFA.CLR_N", "FFB.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "FFA.PRE_N", "FFB.PRE_N"]},
                {"name": "Q0", "nodes": ["FFA.Q", "FFB.CLK"]},
                {"name": "N0", "nodes": ["FFA.Q_N", "FFA.D"]},
                {"name": "Q1", "nodes": ["FFB.Q"]},
                {"name": "N1", "nodes": ["FFB.Q_N", "FFB.D"]},
            ],
        }
        sess_qn = self._new_sess("用 74HC74 构成两位异步加法计数器")
        r_qn = self._call(
            sess_qn,
            "simulate_netlist",
            netlist=nl_qn,
            cycles=12,
            reset_cycles=1,
            assertions=[{"type": "state_sequence", "expected": ["00", "11", "01", "10"], "cycle": True}],
        )
        self.assertTrue(r_qn["ok"], r_qn)
        st_qn = app._evaluate_requirement_states(sess_qn, nl_qn, sess_qn["last_sim"])
        self.assertIn("加法计数方向", st_qn["verified"], st_qn)

    def test_codex_p0_05_masked_and_debug_only_device_rejected(self):
        sess = self._new_sess("使用 74HC161 设计 4 分频电路")
        nl_masked = {
            "title": "假耦合 161",
            "components": [
                {"id": "FFA", "chip": "74HC74", "unit": "A"},
                {"id": "FFB", "chip": "74HC74", "unit": "B"},
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "G1", "chip": "74HC00", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": [{"name": "OUT", "net": "Q1"}, {"name": "DEBUG", "net": "U1_Q0"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "FFA.CLK", "U1.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "FFA.CLR_N", "FFB.CLR_N", "U1.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "FFB.PRE_N", "U1.LD_N", "U1.ENP", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "G1.B"]},
                {"name": "Q0_N", "nodes": ["FFA.Q_N", "FFA.D", "FFB.CLK"]},
                {"name": "Q1", "nodes": ["FFB.Q"]},
                {"name": "Q1_N", "nodes": ["FFB.Q_N", "FFB.D"]},
                {"name": "U1_Q0", "nodes": ["U1.Q0", "G1.A"]},
                {"name": "MASKED_PRE", "nodes": ["G1.Y", "FFA.PRE_N"]},
            ],
        }
        r = self._call(
            sess,
            "simulate_netlist",
            netlist=nl_masked,
            cycles=16,
            reset_cycles=1,
            assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}],
        )
        self.assertTrue(r["ok"], r)
        st = app._evaluate_requirement_states(sess, nl_masked, sess["last_sim"])
        self.assertTrue(any(it["id"].startswith("req_dev:74HC161") and it["state"] == "UNVERIFIED" for it in st["items"]), st)

    def test_codex_p0_06_global_and_targeted_followup_and_title_locking(self):
        sess = self._new_sess(self._exp5_prompt())
        # Draft title with '子题1' MUST NOT jump to sub_3 even if it mentions '右移流水灯'
        sub = app._resolve_active_subtask(sess, {"title": "子题1：右移流水灯"})
        self.assertEqual(sub["id"], "sub_1")

        # Global follow-up applies to sub_1
        app._sync_task_checklist(sess, "另外所有电路都要求 4 分频")
        sc1 = app._resolve_requirement_scope(sess, frozen_subtask_id="sub_1")
        self.assertIn("freq_div", {r["kind"] for r in sc1["effective_requirements"]})

        # Targeted follow-up applies ONLY to sub_2 (NOT sub_1!)
        app._sync_task_checklist(sess, "另外，子题2要求自启动")
        sc1_b = app._resolve_requirement_scope(sess, frozen_subtask_id="sub_1")
        sc2_b = app._resolve_requirement_scope(sess, frozen_subtask_id="sub_2")
        self.assertNotIn("self_start", {r["kind"] for r in sc1_b["effective_requirements"]})
        self.assertIn("self_start", {r["kind"] for r in sc2_b["effective_requirements"]})

    def test_codex_p0_07_and_p1_03_strict_perm_atomic_budget_and_legacy_migration(self):
        # 3-state -> 4-state NOT a bit-order permutation
        self.assertFalse(app._is_valid_bit_order_permutation(["00", "01", "10"], ["00", "10", "01", "11"], orig_cyclic=True, cand_cyclic=True))
        # cycle=False -> True rotation upgrade rejected
        self.assertFalse(app._is_valid_bit_order_permutation(["01", "10", "11", "00"], ["00", "01", "10", "11"], orig_cyclic=False, cand_cyclic=True))

        # Contradiction MUST prevent consuming 1-shot correction budget!
        sess = self._new_sess("1. RS 消抖。2. 用 74HC74 构成两位异步加法计数器，4 分频。")
        sess["active_subtask_id"] = "sub_2"
        down_nl = self._make_async_2bit_counter(trigger_pin="Q")
        self._call(
            sess,
            "simulate_netlist",
            netlist=down_nl,
            cycles=9,
            reset_cycles=1,
            assertions=[{"type": "state_sequence", "expected": ["00", "01", "10", "11"]}],
        )
        self.assertEqual(sess.get("consumed_correction_keys") or [], [])
        self.assertEqual(sess.get("model_assertion_corrections") or [], [])

        # P1-03: Legacy unnormalized JSON sig migrates without SPEC_CONTRACT_DRIFT
        sess_leg = self._new_sess("1. RS 消抖。2. 用 74HC74 构成两位异步加法计数器，4 分频。")
        sess_leg["active_subtask_id"] = "sub_2"
        up_nl = self._make_async_2bit_counter(trigger_pin="Q_N")
        elec_fp = app._canonical_netlist_fp(up_nl)
        legacy_a = {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "10", "01", "11"]}
        legacy_sig = json.dumps(legacy_a, sort_keys=True, ensure_ascii=False)
        sess_leg["session_failed_obligations"] = [{
            "sig": legacy_sig, "type": "output_vector_sequence", "source": "model",
            "subtask_id": "sub_2", "assertion": legacy_a, "min_cycles": 9, "rev": 1, "elec_fp": elec_fp,
        }]
        sess_leg["failed_spec_keys"] = [elec_fp]
        sess_leg["failed_spec_assertions"] = {elec_fp: [legacy_sig]}
        r_mig = self._call(
            sess_leg,
            "simulate_netlist",
            netlist=up_nl,
            cycles=9,
            reset_cycles=1,
            assertions=[{"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "10", "01", "11"], "cycle": True}],
        )
        self.assertTrue(r_mig["ok"], r_mig)
        self.assertEqual(sess_leg["session_failed_obligations"], [])

    def test_codex_p1_01_and_p1_02_same_fp_subtasks_independent_budget_and_cache(self):
        sess = self._new_sess("1. 用 74HC74 构成两位异步加法计数器，4 分频。2. 用 74HC74 构成两位异步加法计数器，4 分频。")
        up_nl = self._make_async_2bit_counter(trigger_pin="Q_N")
        for sid_x in ("sub_1", "sub_2"):
            self._call(
                sess,
                "simulate_netlist",
                netlist=up_nl,
                cycles=9,
                reset_cycles=1,
                assertions=[{"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "01", "10", "11"], "cycle": True}],
            )
            r_fix = self._call(
                sess,
                "simulate_netlist",
                cycles=9,
                reset_cycles=1,
                assertions=[
                    {"type": "freq_div", "output": "Q1", "divisor": 4},
                    {"type": "output_vector_sequence", "outputs": ["Q0", "Q1"], "expected": ["00", "10", "01", "11"], "cycle": True},
                ],
            )
            self.assertTrue(r_fix["ok"], (sid_x, r_fix))
            self.assertTrue(self._call(sess, "render_schematic")["ok"])
            self.assertTrue(self._call(sess, "archive_subboard", title=f"板 {sid_x}", subtask_id=sid_x)["ok"])
        self.assertEqual(len(sess["model_assertion_corrections"]), 2)
        # Positive evidence cache cleared on archive: a new freq_div-only run on same netlist must NOT inherit direction!
        self._call(sess, "simulate_netlist", netlist=up_nl, cycles=9, reset_cycles=1, assertions=[{"type": "freq_div", "output": "Q1", "divisor": 4}])
        st_fresh = app._evaluate_requirement_states(sess, up_nl, sess["last_sim"], explicit_subtask_id="sub_2")
        self.assertIn("加法计数方向", st_fresh["unverified"], st_fresh)

    def test_codex_p1_05_device_negation_freedom_and_sync_role(self):
        ext_neg = app._extract_general_requirements("不用 74HC74，采用 74HC161 设计 4 分频")
        dev_ids_neg = {r["id"] for r in ext_neg if r["kind"] == "required_device"}
        self.assertFalse(any("74HC74" in d for d in dev_ids_neg), dev_ids_neg)
        self.assertTrue(any("74HC161" in d for d in dev_ids_neg), dev_ids_neg)

        ext_free = app._extract_general_requirements("器件不限。可用 74HC161 设计 4 分频")
        self.assertFalse(any(r["kind"] == "required_device" for r in ext_free), ext_free)

        ext_sync = app._extract_general_requirements("用 74HC74 构成同步 4 分频计数器")
        sync_devs = [r for r in ext_sync if r["kind"] == "required_device"]
        self.assertTrue(sync_devs and sync_devs[0]["params"]["role"] != "async_counter", sync_devs)

    def test_codex_p1_07_release_bundle_auditor(self):
        import importlib.util, tempfile, zipfile
        aud_path = Path(__file__).resolve().parent.parent / "packaging" / "audit_release_bundle.py"
        spec = importlib.util.spec_from_file_location("audit_release_bundle", aud_path)
        aud = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(aud)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clean_dir = root / "clean"
            (clean_dir / "_internal" / "pythonnet" / "runtime").mkdir(parents=True)
            (clean_dir / "DigitalLogicAgent.exe").write_bytes(b"MZ")
            (clean_dir / "_internal" / "python312.dll").write_bytes(b"MZ")
            (clean_dir / "_internal" / "pythonnet" / "runtime" / "Python.Runtime.dll").write_bytes(b"MZ")
            self.assertEqual(aud.audit_directory(clean_dir, "windows"), [])
            # Nested private/GPL files & stray binaries MUST be caught!
            dirty_dir = root / "dirty"
            (dirty_dir / "_internal" / "runtime").mkdir(parents=True)
            (dirty_dir / "_internal" / "data").mkdir(parents=True)
            (dirty_dir / "DigitalLogicAgent.exe").write_bytes(b"MZ")
            (dirty_dir / "_internal" / "runtime" / "iverilog.exe").write_bytes(b"MZ")
            (dirty_dir / "_internal" / "data" / "settings.json.bak").write_text("{}", encoding="utf-8")
            (dirty_dir / "_internal" / "stray_evil.dll").write_bytes(b"MZ")
            (dirty_dir / "_internal" / "stray_ext.pyd").write_bytes(b"MZ")
            (dirty_dir / ".env").write_text("KEY=1", encoding="utf-8")
            v = aud.audit_directory(dirty_dir, "windows")
            self.assertGreaterEqual(len(v), 5, v)
            self.assertTrue(any("stray_evil.dll" in x for x in v), v)
            self.assertTrue(any("stray_ext.pyd" in x for x in v), v)
            zpath = root / "dirty.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("_internal/runtime/iverilog.exe", b"MZ")
                zf.writestr("_internal/unknown.dll", b"MZ")
                zf.writestr("settings.json.bak", "{}")
            vz = aud.audit_zip(zpath, "windows")
            self.assertGreaterEqual(len(vz), 3, vz)
            # macOS clean vs stray dylib / Mach-O outside Contents/Frameworks
            mac_clean = root / "DigitalLogicAgent.app"
            (mac_clean / "Contents" / "MacOS").mkdir(parents=True)
            (mac_clean / "Contents" / "Frameworks").mkdir(parents=True)
            (mac_clean / "Contents" / "MacOS" / "DigitalLogicAgent").write_bytes(b"\xcf\xfa\xed\xfeAAAA")
            (mac_clean / "Contents" / "Frameworks" / "libpython3.12.dylib").write_bytes(b"\xcf\xfa\xed\xfeBBBB")
            self.assertEqual(aud.audit_directory(mac_clean, "macos"), [])
            mac_dirty = root / "Dirty.app"
            (mac_dirty / "Contents" / "Resources").mkdir(parents=True)
            (mac_dirty / "Contents" / "Resources" / "sneaky.dylib").write_bytes(b"\xcf\xfa\xed\xfeCCCC")
            (mac_dirty / "Contents" / "Resources" / "vvp_bin").write_bytes(b"\xcf\xfa\xed\xfeDDDD")
            vm = aud.audit_directory(mac_dirty, "macos")
            self.assertGreaterEqual(len(vm), 2, vm)

    def test_r27v3_p0a_archive_evidence_forgery_and_single_task(self):
        sess = self._new_sess("设计 4 分频电路")
        r_b = self._call(sess, "build_seq_module", kind="frequency_divider", divisor=4)
        self.assertTrue(r_b["ok"], r_b)
        r_s = self._call(sess, "simulate_netlist", cycles=16, reset_cycles=1, assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}])
        self.assertTrue(r_s["ok"], r_s)
        self.assertTrue(self._call(sess, "render_schematic")["ok"])
        self.assertTrue(self._call(sess, "archive_subboard", title="4分频板", clear_draft=True)["ok"])
        # Valid single-task archived board passes initially
        g0 = app._evaluate_delivery_gate(sess, None, None, mode="final")
        self.assertTrue(g0["delivery_complete"], g0)
        # Adding a new requirement invalidates old archive_evidence revision!
        app._sync_task_checklist(sess, "另外所有电路都要求自启动")
        g1 = app._evaluate_delivery_gate(sess, None, None, mode="final")
        self.assertFalse(g1["delivery_complete"], g1)
        # SIM_ONLY single board must NOT pass
        sess_bad = self._new_sess("设计 4 分频电路")
        sess_bad["completed_boards"] = [{"tier": "SIM_ONLY"}]
        self.assertFalse(app._evaluate_delivery_gate(sess_bad, None, None, mode="final")["delivery_complete"])
        # Tampered multi-subtask netlist / revision=0 / empty elec_fp must NOT pass
        sess_m = self._new_sess("1. 设计 4 分频电路。2. 设计 4 分频电路。")
        self._call(sess_m, "build_seq_module", kind="frequency_divider", divisor=4)
        self._call(sess_m, "simulate_netlist", cycles=16, reset_cycles=1, assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}])
        self._call(sess_m, "render_schematic")
        self.assertTrue(self._call(sess_m, "archive_subboard", title="板1", subtask_id="sub_1")["ok"])
        self._call(sess_m, "build_seq_module", kind="frequency_divider", divisor=4)
        self._call(sess_m, "simulate_netlist", cycles=16, reset_cycles=1, assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}])
        self._call(sess_m, "render_schematic")
        self.assertTrue(self._call(sess_m, "archive_subboard", title="板2", subtask_id="sub_2")["ok"])
        self.assertTrue(app._evaluate_delivery_gate(sess_m, None, None, mode="final")["delivery_complete"])
        sess_m["completed_boards"][0]["netlist"]["title"] = "changed"
        sess_m["completed_boards"][0]["netlist"]["components"].append({"id": "EXTRA", "chip": "74HC04", "unit": "A"})
        self.assertFalse(app._evaluate_delivery_gate(sess_m, None, None, mode="final")["delivery_complete"])

    def test_r27v3_p0b_short_window_spoof_cyclic_vector_rejected(self):
        sess = self._new_sess("按 Q1、Q0 输出 00→01→10 循环")
        up_nl = self._make_async_2bit_counter(trigger_pin="Q_N")
        r = self._call(
            sess,
            "simulate_netlist",
            netlist=up_nl,
            cycles=3,
            reset_cycles=1,
            assertions=[{"type": "output_vector_sequence", "outputs": ["Q1", "Q0"], "expected": ["00", "01", "10"], "cycle": True}],
        )
        self.assertTrue(r["ok"], r)
        st = app._evaluate_requirement_states(sess, up_nl, sess["last_sim"])
        vec_items = [it for it in st["items"] if it["kind"] == "output_vector_sequence"]
        self.assertTrue(vec_items and vec_items[0]["state"] == "UNVERIFIED", st)
        self.assertTrue(self._call(sess, "render_schematic")["ok"])
        ar = self._call(sess, "archive_subboard", title="短窗口伪周期")
        self.assertFalse(ar["ok"], ar)

    def test_r27v3_p0c_vector_syntax_and_when_inputs(self):
        r1 = app._extract_required_vector_sequences("按 Q0、Q1 输出：\n00、01、10、11 循环")
        self.assertTrue(r1 and r1[0]["params"]["expected"] == ["00", "01", "10", "11"], r1)
        r2 = app._extract_required_vector_sequences("输出（Q0,Q1）：（00）→（01）→（10）→（11）循环")
        self.assertTrue(r2 and r2[0]["params"]["expected"] == ["00", "01", "10", "11"] and r2[0]["params"]["outputs"] == ["Q0", "Q1"], r2)
        r3 = app._extract_required_vector_sequences("按 Q0、Q1 输出 00→01→\n10→11 循环")
        self.assertTrue(r3 and r3[0]["params"]["expected"] == ["00", "01", "10", "11"], r3)
        ra = app._extract_required_vector_sequences("当 A=1 时按 Q1、Q0 输出 00→01→10→11 循环")
        rb = app._extract_required_vector_sequences("当 A=0 时按 Q1、Q0 输出 00→01→10→11 循环")
        self.assertTrue(ra and rb and ra[0]["id"] != rb[0]["id"], (ra, rb))
        sess = self._new_sess("当 A=1 时按 Q1、Q0 输出 00→01→10→11 循环")
        up_nl = self._make_async_2bit_counter(trigger_pin="Q_N")
        self._call(
            sess,
            "simulate_netlist",
            netlist=up_nl,
            cycles=12,
            reset_cycles=1,
            assertions=[{"type": "output_vector_sequence", "outputs": ["Q1", "Q0"], "expected": ["00", "01", "10", "11"], "cycle": True}],
        )
        st = app._evaluate_requirement_states(sess, up_nl, sess["last_sim"])
        vec_items = [it for it in st["items"] if it["kind"] == "output_vector_sequence"]
        self.assertTrue(vec_items and vec_items[0]["state"] == "UNVERIFIED", st)

    def test_r27v3_p0d_explicit_bit_width_enforced(self):
        sess = self._new_sess("用 74HC74 构成三位异步二进制加法计数器")
        up_2bit = self._make_async_2bit_counter(trigger_pin="Q_N")
        self._call(
            sess,
            "simulate_netlist",
            netlist=up_2bit,
            cycles=12,
            reset_cycles=1,
            assertions=[{"type": "output_vector_sequence", "outputs": ["Q1", "Q0"], "expected": ["00", "01", "10", "11"], "cycle": True}],
        )
        st = app._evaluate_requirement_states(sess, up_2bit, sess["last_sim"])
        self.assertIn("加法计数方向", st["unverified"], st)
        self.assertTrue(any(it["kind"] == "required_device" and it["state"] == "UNVERIFIED" for it in st["items"]), st)

    def test_r27v3_p0e_debug_bypass_and_double_inverter_rejected(self):
        sess = self._new_sess("使用 74HC161 设计 4 分频电路")
        nl_masked = {
            "title": "假耦合 161",
            "components": [
                {"id": "FFA", "chip": "74HC74", "unit": "A"},
                {"id": "FFB", "chip": "74HC74", "unit": "B"},
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "G1", "chip": "74HC00", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": [{"name": "OUT", "net": "Q1"}, {"name": "DEBUG", "net": "U1_Q0"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "FFA.CLK", "U1.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "FFA.CLR_N", "FFB.CLR_N", "U1.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "FFB.PRE_N", "U1.LD_N", "U1.ENP", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "G1.B"]},
                {"name": "Q0_N", "nodes": ["FFA.Q_N", "FFA.D", "FFB.CLK"]},
                {"name": "Q1", "nodes": ["FFB.Q"]},
                {"name": "Q1_N", "nodes": ["FFB.Q_N", "FFB.D"]},
                {"name": "U1_Q0", "nodes": ["U1.Q0", "G1.A"]},
                {"name": "MASKED_PRE", "nodes": ["G1.Y", "FFA.PRE_N"]},
            ],
        }
        r = self._call(
            sess,
            "simulate_netlist",
            netlist=nl_masked,
            cycles=16,
            reset_cycles=1,
            assertions=[
                {"type": "freq_div", "output": "OUT", "divisor": 4},
                {"type": "freq_div", "output": "DEBUG", "divisor": 2},
                {"type": "output_sequence", "output": "DEBUG", "expected": "0101"},
            ],
        )
        self.assertTrue(r["ok"], r)
        st = app._evaluate_requirement_states(sess, nl_masked, sess["last_sim"])
        self.assertTrue(any(it["id"].startswith("req_dev:74HC161") and it["state"] == "UNVERIFIED" for it in st["items"]), st)

        # Double NAND inverter identity buffer on 74HC74 divider output MUST be rejected!
        sess_di = self._new_sess("使用 74HC00。设计 4 分频电路")
        nl_di = {
            "title": "双反相绕过",
            "components": [
                {"id": "FFA", "chip": "74HC74", "unit": "A"},
                {"id": "FFB", "chip": "74HC74", "unit": "B"},
                {"id": "G1", "chip": "74HC00", "unit": "A"},
                {"id": "G2", "chip": "74HC00", "unit": "B"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": [{"name": "OUT", "net": "OUT_NET"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "FFA.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "FFA.CLR_N", "FFB.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "FFA.PRE_N", "FFB.PRE_N"]},
                {"name": "Q0_N", "nodes": ["FFA.Q_N", "FFA.D", "FFB.CLK"]},
                {"name": "Q1", "nodes": ["FFB.Q", "G1.A", "G1.B"]},
                {"name": "Q1_N", "nodes": ["FFB.Q_N", "FFB.D"]},
                {"name": "MID", "nodes": ["G1.Y", "G2.A", "G2.B"]},
                {"name": "OUT_NET", "nodes": ["G2.Y"]},
            ],
        }
        r_di = self._call(sess_di, "simulate_netlist", netlist=nl_di, cycles=16, reset_cycles=1, assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}])
        self.assertTrue(r_di["ok"], r_di)
        st_di = app._evaluate_requirement_states(sess_di, nl_di, sess_di["last_sim"])
        self.assertTrue(any(it["id"].startswith("req_dev:74HC00") and it["state"] == "UNVERIFIED" for it in st_di["items"]), st_di)

    def test_r27v3_p0f_first_turn_preamble_and_multi_target_followup(self):
        sess = self._new_sess("所有电路都必须使用 74HC161。\n1. 设计4分频电路。\n2. 设计4分频电路。")
        sc1 = app._resolve_requirement_scope(sess, frozen_subtask_id="sub_1")
        sc2 = app._resolve_requirement_scope(sess, frozen_subtask_id="sub_2")
        self.assertTrue(any("74HC161" in r["id"] for r in sc1["effective_requirements"]), sc1)
        self.assertTrue(any("74HC161" in r["id"] for r in sc2["effective_requirements"]), sc2)
        app._sync_task_checklist(sess, "另外，子题1要求自启动，子题2要求8分频")
        sc1_b = app._resolve_requirement_scope(sess, frozen_subtask_id="sub_1")
        sc2_b = app._resolve_requirement_scope(sess, frozen_subtask_id="sub_2")
        self.assertIn("self_start", {r["kind"] for r in sc1_b["effective_requirements"]})
        self.assertNotIn("freq_div:8", {r["id"] for r in sc1_b["effective_requirements"]})
        self.assertNotIn("self_start", {r["kind"] for r in sc2_b["effective_requirements"]})
        self.assertIn("freq_div:8", {r["id"] for r in sc2_b["effective_requirements"]})

    def test_r27v3_p0g_two_round_contradiction_blocks_clearing_and_budget(self):
        sess = self._new_sess("1. RS 消抖。2. 用 74HC74 构成两位异步加法计数器，4 分频。")
        sess["active_subtask_id"] = "sub_2"
        down_nl = self._make_async_2bit_counter(trigger_pin="Q")
        r1 = self._call(
            sess,
            "simulate_netlist",
            netlist=down_nl,
            cycles=9,
            reset_cycles=1,
            assertions=[{"type": "state_sequence", "expected": ["00", "11", "10", "01"]}],
        )
        self.assertFalse(r1["ok"], r1)
        self.assertEqual(len(sess.get("session_failed_obligations") or []), 1)
        self.assertEqual(sess.get("consumed_correction_keys") or [], [])
        # Round 2 submits a SPEC_PASS permutation candidate — MUST STILL stay blocked with 1 obligation and 0 consumed!
        r2 = self._call(
            sess,
            "simulate_netlist",
            cycles=9,
            reset_cycles=1,
            assertions=[{"type": "state_sequence", "expected": ["00", "11", "01", "10"]}],
        )
        self.assertFalse(r2["ok"], r2)
        self.assertEqual(len(sess.get("session_failed_obligations") or []), 1, sess.get("session_failed_obligations"))
        self.assertEqual(sess.get("consumed_correction_keys") or [], [], sess.get("consumed_correction_keys"))

    def test_r27v3_p1b_clear_draft_false_does_not_leak_seq_evidence(self):
        sess = self._new_sess("1. 设计 4 分频电路，输出序列 0110。2. 设计 4 分频电路，输出序列 0110。")
        r_b = self._call(sess, "build_seq_module", kind="frequency_divider", divisor=4)
        self.assertTrue(r_b["ok"], r_b)
        r1 = self._call(
            sess,
            "simulate_netlist",
            cycles=16,
            reset_cycles=1,
            assertions=[
                {"type": "freq_div", "output": "OUT", "divisor": 4},
                {"type": "output_sequence", "output": "OUT", "expected": "0110"},
            ],
        )
        self.assertTrue(r1["ok"], r1)
        self.assertTrue(self._call(sess, "render_schematic")["ok"])
        self.assertTrue(self._call(sess, "archive_subboard", title="板1", subtask_id="sub_1", clear_draft=False)["ok"])
        # Without clearing draft, sub_2 runs freq_div ONLY -> MUST NOT inherit sub_1's 0110!
        r2 = self._call(sess, "simulate_netlist", cycles=16, reset_cycles=1, assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}])
        self.assertFalse(r2["ok"], r2)
        self.assertEqual(r2.get("code"), "SPEC_COVERAGE_INCOMPLETE", r2)
        st2 = app._evaluate_requirement_states(sess, sess["draft_netlist"], sess["last_sim"], explicit_subtask_id="sub_2")
        self.assertTrue(any(it["id"] == "output_seq:0110" and it["state"] == "UNVERIFIED" for it in st2["items"]), st2)

    def test_r27v3_p1c_6bit_ripple_counter_direction_verified(self):
        sess = self._new_sess("用 74HC74 构成六位异步二进制加法计数器")
        sess["inventory_overrides"] = {"74HC74": 3}
        nl6 = self._make_async_nbit_counter(6, trigger_pin="Q_N")
        exp_6 = [format(i, "06b")[::-1] for i in range(64)]
        r_s = self._call(sess, "simulate_netlist", netlist=nl6, cycles=192, reset_cycles=1, assertions=[{"type": "state_sequence", "expected": exp_6, "cycle": True}])
        self.assertTrue(r_s["ok"], r_s)
        st = app._evaluate_requirement_states(sess, sess["draft_netlist"], sess["last_sim"])
        self.assertIn("加法计数方向", st["verified"], st)

    def test_r27v3_p1d_msi_161_mod5_state_sequence_device_verified(self):
        sess = self._new_sess("用 74HC161 设计模 5 加法计数器")
        nl_m5 = {
            "title": "74HC161 模5",
            "components": [{"id": "U1", "chip": "74HC161", "unit": "A"}, {"id": "G1", "chip": "74HC00", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": [{"name": "Q0", "net": "Q0"}, {"name": "Q1", "net": "Q1"}, {"name": "Q2", "net": "Q2"}, {"name": "Q3", "net": "Q3"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "U1.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "U1.ENP", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                {"name": "Q0", "nodes": ["U1.Q0"]},
                {"name": "Q1", "nodes": ["U1.Q1"]},
                {"name": "Q2", "nodes": ["U1.Q2", "G1.A", "G1.B"]},
                {"name": "Q3", "nodes": ["U1.Q3"]},
                {"name": "LD_N", "nodes": ["G1.Y", "U1.LD_N"]},
            ],
        }
        r = self._call(
            sess,
            "simulate_netlist",
            netlist=nl_m5,
            cycles=16,
            reset_cycles=1,
            assertions=[
                {"type": "period", "expected": 5},
                {"type": "state_sequence", "expected": ["0000", "0001", "0010", "0011", "0100"], "cycle": True},
            ],
        )
        self.assertTrue(r["ok"], r)
        st = app._evaluate_requirement_states(sess, nl_m5, sess["last_sim"])
        self.assertTrue(any(it["id"].startswith("req_dev:74HC161") and it["state"] == "VERIFIED" for it in st["items"]), st)

    def test_r27v3_p1e_valid_74hc00_frequency_divider_verified(self):
        sess = self._new_sess("使用 74HC00 设计 4 分频电路")
        r_b = self._call(sess, "build_seq_module", kind="frequency_divider", divisor=4)
        if r_b["ok"] and any(str(c.get("chip") or "").upper() == "74HC00" for c in (sess["draft_netlist"].get("components") or [])):
            r_s = self._call(sess, "simulate_netlist", cycles=16, reset_cycles=1, assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}])
            self.assertTrue(r_s["ok"], r_s)
            st = app._evaluate_requirement_states(sess, sess["draft_netlist"], sess["last_sim"])
            self.assertTrue(any(it["id"].startswith("req_dev:74HC00") and it["state"] == "VERIFIED" for it in st["items"]), st)
        else:
            # Explicit NAND-feedback 74HC00-participating divider fallback
            nl_fd00 = {
                "title": "74HC00 参与 4 分频",
                "components": [
                    {"id": "U1", "chip": "74HC161", "unit": "A"},
                    {"id": "G1", "chip": "74HC00", "unit": "A"},
                ],
                "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
                "outputs": [{"name": "OUT", "net": "Q1"}],
                "nets": [
                    {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                    {"name": "RST_N", "nodes": ["RST_N", "U1.CLR_N"]},
                    {"name": "VCC", "nodes": ["VCC", "U1.ENP", "U1.ENT"]},
                    {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3"]},
                    {"name": "Q0", "nodes": ["U1.Q0", "G1.A"]},
                    {"name": "Q1", "nodes": ["U1.Q1", "G1.B"]},
                    {"name": "LD_N", "nodes": ["G1.Y", "U1.LD_N"]},
                ],
            }
            r_s = self._call(sess, "simulate_netlist", netlist=nl_fd00, cycles=16, reset_cycles=1, assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}])
            self.assertTrue(r_s["ok"], r_s)
            st = app._evaluate_requirement_states(sess, nl_fd00, sess["last_sim"])
            self.assertTrue(any(it["id"].startswith("req_dev:74HC00") and it["state"] == "VERIFIED" for it in st["items"]), st)

    def test_r27v3_p1f_forbidden_device_equal_spacing_and_sync_mode(self):
        ext = app._extract_general_requirements("不用 74HC74，采用 74HC161 设计等间隔 4 分频")
        ids = {r["id"] for r in ext}
        self.assertIn("forbid_dev:74HC74", ids, ext)
        self.assertTrue(any(i.startswith("req_dev:74HC161") for i in ids), ext)
        sess_f = self._new_sess("不用 74HC74，采用 74HC161 设计等间隔 4 分频")
        up_74 = self._make_async_2bit_counter(trigger_pin="Q_N")
        r_f = self._call(sess_f, "simulate_netlist", netlist=up_74, cycles=12, reset_cycles=1, assertions=[{"type": "freq_div", "output": "Q1", "divisor": 4}])
        self.assertFalse(r_f["ok"], r_f)
        # Sync 74HC74 requirement rejects async ripple counter
        sess_sy = self._new_sess("用 74HC74 构成同步 4 分频计数器")
        self._call(sess_sy, "simulate_netlist", netlist=up_74, cycles=12, reset_cycles=1, assertions=[{"type": "freq_div", "output": "Q1", "divisor": 4}])
        st_sy = app._evaluate_requirement_states(sess_sy, up_74, sess_sy["last_sim"])
        self.assertTrue(any(it["id"].startswith("req_dev:74HC74") and it["state"] == "UNVERIFIED" for it in st_sy["items"]), st_sy)

    def test_r27v3_self_audit_closure_revs_modulo_3port_and_general_role(self):
        # 1) Future revision 999 rejected, while targeted follow-up on sub_2 does NOT invalidate archived sub_1!
        sess = self._new_sess("1. 设计 4 分频电路。2. 设计 4 分频电路。")
        self._call(sess, "build_seq_module", kind="frequency_divider", divisor=4)
        self._call(sess, "simulate_netlist", cycles=16, reset_cycles=1, assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}])
        self._call(sess, "render_schematic")
        self.assertTrue(self._call(sess, "archive_subboard", title="板1", subtask_id="sub_1")["ok"])
        # Targeted follow-up on sub_2 ONLY
        app._sync_task_checklist(sess, "另外，子题2要求自启动")
        self._call(sess, "build_seq_module", kind="frequency_divider", divisor=4)
        self._call(sess, "simulate_netlist", cycles=16, reset_cycles=1, check_self_start=True, assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}])
        self._call(sess, "render_schematic")
        self.assertTrue(self._call(sess, "archive_subboard", title="板2", subtask_id="sub_2")["ok"])
        g_ok = app._evaluate_delivery_gate(sess, None, None, mode="final")
        self.assertTrue(g_ok["delivery_complete"], g_ok)
        # Forged future revision 999 MUST be rejected!
        sess["task_requirements"]["subtasks"][0]["archive_evidence"]["requirement_revision"] = 999
        g_fut = app._evaluate_delivery_gate(sess, None, None, mode="final")
        self.assertFalse(g_fut["delivery_complete"], g_fut)

        # 2) 4-state counter MUST NOT pass explicit 6-state cyclic requirement '00→01→10→11→00→01'
        sess_6 = self._new_sess("按 Q1、Q0 输出 00→01→10→11→00→01 循环")
        up_2 = self._make_async_2bit_counter(trigger_pin="Q_N")
        self._call(
            sess_6,
            "simulate_netlist",
            netlist=up_2,
            cycles=16,
            reset_cycles=1,
            assertions=[{"type": "output_vector_sequence", "outputs": ["Q1", "Q0"], "expected": ["00", "01", "10", "11"], "cycle": True}],
        )
        st_6 = app._evaluate_requirement_states(sess_6, up_2, sess_6["last_sim"])
        vec_6 = [it for it in st_6["items"] if it["kind"] == "output_vector_sequence"]
        self.assertTrue(vec_6 and vec_6[0]["state"] != "VERIFIED", st_6)

        # 3) 3-port comma-separated vector order ('按 Q2, Q1, Q0 输出 ...') preserves ordered=True!
        r3p = app._extract_required_vector_sequences("按 Q2, Q1, Q0 输出 000→001→010→011→100→101→110→111 循环")
        self.assertTrue(r3p and r3p[0]["params"]["ordered"] is True and r3p[0]["params"]["outputs"] == ["Q2", "Q1", "Q0"], r3p)

        # 4) Separate-sentence / global-preamble device constraint ('使用 74HC161。设计 4 分频') still rejects DEBUG bypass!
        sess_sep = self._new_sess("使用 74HC161。设计 4 分频电路。")
        nl_masked = {
            "title": "分句假耦合 161",
            "components": [
                {"id": "FFA", "chip": "74HC74", "unit": "A"},
                {"id": "FFB", "chip": "74HC74", "unit": "B"},
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "G1", "chip": "74HC00", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": [{"name": "OUT", "net": "Q1"}, {"name": "DEBUG", "net": "U1_Q0"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "FFA.CLK", "U1.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "FFA.CLR_N", "FFB.CLR_N", "U1.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "FFB.PRE_N", "U1.LD_N", "U1.ENP", "U1.ENT"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "G1.B"]},
                {"name": "Q0_N", "nodes": ["FFA.Q_N", "FFA.D", "FFB.CLK"]},
                {"name": "Q1", "nodes": ["FFB.Q"]},
                {"name": "Q1_N", "nodes": ["FFB.Q_N", "FFB.D"]},
                {"name": "U1_Q0", "nodes": ["U1.Q0", "G1.A"]},
                {"name": "MASKED_PRE", "nodes": ["G1.Y", "FFA.PRE_N"]},
            ],
        }
        self._call(
            sess_sep,
            "simulate_netlist",
            netlist=nl_masked,
            cycles=16,
            reset_cycles=1,
            assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}, {"type": "freq_div", "output": "DEBUG", "divisor": 2}],
        )
        st_sep = app._evaluate_requirement_states(sess_sep, nl_masked, sess_sep["last_sim"])
        self.assertTrue(any(it["id"].startswith("req_dev:74HC161") and it["state"] == "UNVERIFIED" for it in st_sep["items"]), st_sep)

        # 5) Single NAND inverter tacked onto 74HC74 4-divider output MUST NOT satisfy '使用 74HC00。设计 4 分频电路'
        sess_si = self._new_sess("使用 74HC00。设计 4 分频电路")
        nl_si = {
            "title": "单反相绕过",
            "components": [
                {"id": "FFA", "chip": "74HC74", "unit": "A"},
                {"id": "FFB", "chip": "74HC74", "unit": "B"},
                {"id": "G1", "chip": "74HC00", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "RST_N", "kind": "reset_n", "default": 1}],
            "outputs": [{"name": "OUT", "net": "OUT_NET"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "FFA.CLK"]},
                {"name": "RST_N", "nodes": ["RST_N", "FFA.CLR_N", "FFB.CLR_N"]},
                {"name": "VCC", "nodes": ["VCC", "FFA.PRE_N", "FFB.PRE_N"]},
                {"name": "Q0_N", "nodes": ["FFA.Q_N", "FFA.D", "FFB.CLK"]},
                {"name": "Q1", "nodes": ["FFB.Q", "G1.A", "G1.B"]},
                {"name": "Q1_N", "nodes": ["FFB.Q_N", "FFB.D"]},
                {"name": "OUT_NET", "nodes": ["G1.Y"]},
            ],
        }
        self._call(sess_si, "simulate_netlist", netlist=nl_si, cycles=16, reset_cycles=1, assertions=[{"type": "freq_div", "output": "OUT", "divisor": 4}])
        st_si = app._evaluate_requirement_states(sess_si, nl_si, sess_si["last_sim"])
        self.assertTrue(any(it["id"].startswith("req_dev:74HC00") and it["state"] == "UNVERIFIED" for it in st_si["items"]), st_si)

    def test_r27v3_exp6_no_false_subtask_split_const_vectors_and_multibranch_recovery(self):
        exp6_prompt = (
            "请按「示例六：可控计数型序列信号发生器」的规范设计电路并完成仿真与出图：\n"
            "使用同步四位二进制计数器 74HC161 与数据选择器搭建可控序列信号发生器："
            "当控制输入 x=0 时循环输出序列 01100011；当 x=1 时循环输出序列 11001010。"
        )
        # 1) Must NOT split controllable operating modes on semicolon into 2 subtasks!
        self.assertEqual(app._extract_subtasks(exp6_prompt), [])
        nl6 = TestRound18SimulatorTimingAndLoopGuards._make_lab6_mux_seq_gen()

        # 2) Two separate constant-vector runs (without explicit when_inputs) certify BOTH X=0 and X=1!
        sess_a = self._new_sess(exp6_prompt)
        self.assertEqual(app._get_session_subtasks(sess_a), [])
        r_a0 = self._call(
            sess_a,
            "simulate_netlist",
            netlist=nl6,
            cycles=8,
            reset_cycles=1,
            vectors=[{"x": 0}] * 8,
            assertions=[{"type": "output_sequence", "output": "Y", "expected": "01100011"}],
        )
        self.assertTrue(r_a0["ok"], r_a0)
        r_a1 = self._call(
            sess_a,
            "simulate_netlist",
            cycles=8,
            reset_cycles=1,
            vectors=[{"x": 1}] * 8,
            assertions=[{"type": "output_sequence", "output": "Y", "expected": "11001010"}],
        )
        self.assertTrue(r_a1["ok"], r_a1)
        st_a = app._evaluate_requirement_states(sess_a, nl6, sess_a["last_sim"])
        self.assertEqual(st_a["unverified"], [], st_a)
        self.assertTrue(self._call(sess_a, "render_schematic")["ok"])
        g_a = app._evaluate_delivery_gate(sess_a, nl6, sess_a["last_sim"], mode="final")
        self.assertTrue(g_a["delivery_complete"], g_a)

        # 3) Mixed single-mode call gives multi-branch hint, and following up with x=1 ONLY clears cleanly!
        sess_b = self._new_sess(exp6_prompt)
        r_mix = self._call(
            sess_b,
            "simulate_netlist",
            netlist=nl6,
            cycles=8,
            reset_cycles=1,
            vectors=[{"x": 0}] * 8,
            assertions=[
                {"type": "output_sequence", "output": "Y", "expected": "01100011"},
                {"type": "output_sequence", "output": "Y", "expected": "11001010"},
            ],
        )
        self.assertFalse(r_mix["ok"], r_mix)
        self.assertIn("多分支提示", str(r_mix.get("hint") or ""), r_mix)
        r_b1 = self._call(
            sess_b,
            "simulate_netlist",
            cycles=8,
            reset_cycles=1,
            vectors=[{"x": 1}] * 8,
            assertions=[{"type": "output_sequence", "output": "Y", "expected": "11001010"}],
        )
        self.assertTrue(r_b1["ok"], r_b1)
        self.assertEqual(sess_b["session_failed_obligations"], [])
        self.assertTrue(self._call(sess_b, "render_schematic")["ok"])
        g_b = app._evaluate_delivery_gate(sess_b, nl6, sess_b["last_sim"], mode="final")
        self.assertTrue(g_b["delivery_complete"], g_b)


class TestRound29RecoveryAndAcceptanceFixes(unittest.TestCase):
    """R29 P0-1..P0-5 + P1 regression tests replaying s_yi3eiduo and s_5c9wpsqa failure modes."""

    def _new_sess(self, req: str = ""):
        sid = "ut_r29_" + uuid.uuid4().hex[:8]
        sess = app._get_session(sid)
        self.addCleanup(app._delete_session, sid)
        if req:
            sess["initial_user_request"] = req
            app._sync_task_checklist(sess, req)
        return sess

    def _make_exp6_netlist(self, *, en_net: str = "GND") -> dict:
        return {
            "title": "可控计数型序列信号发生器",
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A"},
                {"id": "U2", "chip": "74HC151", "unit": "A"},
                {"id": "U3A", "chip": "74HC04", "unit": "A"},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "x", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U1.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT", "U2.I1", "U2.I6"] + (["U2.E_N"] if en_net == "VCC" else [])},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.I3", "U2.I5"] + (["U2.E_N"] if en_net == "GND" else [])},
                {"name": "x", "nodes": ["x", "U2.I0", "U2.I4", "U3A.A"]},
                {"name": "NOTX", "nodes": ["U3A.Y", "U2.I2", "U2.I7"]},
                {"name": "Q0", "nodes": ["U1.Q0", "U2.S0"]},
                {"name": "Q1", "nodes": ["U1.Q1", "U2.S1"]},
                {"name": "Q2", "nodes": ["U1.Q2", "U2.S2"]},
                {"name": "Y", "nodes": ["U2.Y"]},
            ],
        }

    def test_p0_4_and_p1_static_disable_semantic_warnings(self):
        # 1) 74HC151 with E_N=VCC and Y driving output -> MUX_DISABLED semantic warning (not ERC error!)
        nl_dis = self._make_exp6_netlist(en_net="VCC")
        erc_dis = simulator.check_erc(nl_dis)
        self.assertTrue(erc_dis["ok"], erc_dis)
        sem_dis = app._extract_semantic_warnings(erc_dis)
        self.assertTrue(any("74HC151" in w and "E_N" in w for w in sem_dis), sem_dis)

        # 2) Unused idle 74HC151 (outputs unconnected, no fanout) -> MUST NOT spam semantic warning!
        nl_idle = {
            "title": "Idle MUX",
            "components": [{"id": "U2", "chip": "74HC151", "unit": "A"}],
            "inputs": [],
            "outputs": [],
            "nets": [
                {"name": "VCC", "nodes": ["VCC", "U2.E_N"]},
                {"name": "GND", "nodes": ["GND", "U2.S0", "U2.S1", "U2.S2", "U2.I0", "U2.I1", "U2.I2", "U2.I3", "U2.I4", "U2.I5", "U2.I6", "U2.I7"]},
            ],
        }
        sem_idle = app._extract_semantic_warnings(simulator.check_erc(nl_idle))
        self.assertFalse(any("74HC151" in w for w in sem_idle), sem_idle)

        # 3) 74HC138 disabled + 74HC194 hold locked + 74HC374 OE_N=VCC (all with active output)
        nl_misc = {
            "title": "Static disable suite",
            "components": [
                {"id": "U1", "chip": "74HC138", "unit": "A"},
                {"id": "U2", "chip": "74HC194", "unit": "A"},
                {"id": "U3", "chip": "74HC374", "unit": "A"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [
                {"name": "D0", "net": "D0"},
                {"name": "S0", "net": "S0"},
                {"name": "R0", "net": "R0"},
            ],
            "nets": [
                {"name": "CLK", "nodes": ["CLK", "U2.CLK", "U3.CLK"]},
                {"name": "VCC", "nodes": ["VCC", "U2.CLR_N", "U3.OE_N"]},
                {"name": "GND", "nodes": ["GND", "U1.G1", "U1.G2A_N", "U1.G2B_N", "U1.A", "U1.B", "U1.C",
                                          "U2.S0", "U2.S1", "U2.SR", "U2.SL", "U2.D0", "U2.D1", "U2.D2", "U2.D3",
                                          "U3.D0", "U3.D1", "U3.D2", "U3.D3", "U3.D4", "U3.D5", "U3.D6", "U3.D7"]},
                {"name": "D0", "nodes": ["U1.Y0_N"]},
                {"name": "S0", "nodes": ["U2.Q0"]},
                {"name": "R0", "nodes": ["U3.Q0"]},
            ],
        }
        sem_misc = app._extract_semantic_warnings(simulator.check_erc(nl_misc))
        self.assertTrue(any("74HC138" in w for w in sem_misc), sem_misc)
        self.assertTrue(any("74HC194" in w and "保持" in w for w in sem_misc), sem_misc)
        self.assertTrue(any("74HC374" in w and "高阻态" in w for w in sem_misc), sem_misc)

    def test_p0_2_and_p0_3_acceptance_config_guard_and_broken_circuit_rejection(self):
        req6 = "请按「示例六：可控计数型序列信号发生器」的规范设计电路并完成仿真与出图：\n使用同步四位二进制计数器 74HC161 与数据选择器搭建可控序列信号发生器：当控制输入 x=0 时循环输出序列 01100011；当 x=1 时循环输出序列 11001010。"
        # 1) Malformed non-list assertions (replaying s_5c9wpsqa R25) -> rejected immediately!
        sess_bad = self._new_sess(req6)
        nl_ok = self._make_exp6_netlist(en_net="GND")
        r_str, _, _ = app._execute_tool("simulate_netlist", {"netlist": nl_ok, "cycles": 8, "assertions": "[{'type':'output_sequence'"}, sess_bad)
        self.assertFalse(r_str["ok"])
        self.assertEqual(r_str["code"], "ASSERTION_BINDING_ERROR")
        self.assertEqual(sess_bad["session_failed_obligations"], [])

        # 2) Good circuit + unconditional [01100011, 11001010] on x=0 -> verifies 01100011, does NOT lock bogus 11001010 obligation, returns structured retry!
        sess_ok = self._new_sess(req6)
        r_mix, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_ok,
                "cycles": 8,
                "reset_cycles": 0,
                "vector_layout": "run_only",
                "vectors": [{"x": 0}] * 8,
                "assertions": [
                    {"type": "output_sequence", "output": "Y", "expected": "01100011"},
                    {"type": "output_sequence", "output": "Y", "expected": "11001010"},
                ],
            },
            sess_ok,
        )
        self.assertFalse(r_mix["ok"])
        self.assertEqual(r_mix["code"], "ACCEPTANCE_CONFIG_ERROR")
        self.assertEqual(sess_ok["session_failed_obligations"], [])
        self.assertTrue(r_mix.get("missing_conditions"))
        self.assertIn("combined_run", r_mix.get("suggested_retry") or {})
        self.assertIn("separate_runs", r_mix.get("suggested_retry") or {})
        self.assertIn("多分支提示", r_mix.get("hint") or "")
        # P1-1: Directly execute suggested_retry["combined_run"] against simulate_netlist -> MUST reach SPEC_PASS!
        comb_retry = (r_mix.get("suggested_retry") or {}).get("combined_run") or {}
        self.assertIsInstance(comb_retry.get("vectors"), list)
        self.assertEqual(len(comb_retry["vectors"]), 16)
        r_comb, _, _ = app._execute_tool("simulate_netlist", comb_retry, sess_ok)
        self.assertTrue(r_comb["ok"], r_comb)
        self.assertEqual(r_comb["validation_status"], "SPEC_PASS")

        # 3) Broken circuit (U2.E_N=VCC, replaying s_yi3eiduo!) -> MUST STILL fail 01100011 genuinely AND surface static semantic warning in hint!
        sess_brk = self._new_sess(req6)
        nl_brk = self._make_exp6_netlist(en_net="VCC")
        r_brk, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_brk,
                "cycles": 8,
                "reset_cycles": 0,
                "vector_layout": "run_only",
                "vectors": [{"x": 0}] * 8,
                "assertions": [
                    {"type": "output_sequence", "output": "Y", "expected": "01100011"},
                    {"type": "output_sequence", "output": "Y", "expected": "11001010"},
                ],
            },
            sess_brk,
        )
        self.assertFalse(r_brk["ok"])
        self.assertIn("静态语义告警", r_brk.get("hint") or "")
        self.assertIn("E_N", r_brk.get("hint") or "")
        # Only the genuinely executed branch (01100011) is recorded as a failed obligation; 11001010 (0 ticks) is NOT!
        self.assertEqual(len(sess_brk["session_failed_obligations"]), 1)
        self.assertEqual(sess_brk["session_failed_obligations"][0]["assertion"]["expected"], "01100011")

        # 4) Astra P0-1 & P0-2 adversarial counterexamples:
        # 4a) Foil assertion on broken constant-0 circuit (no task_requirements) MUST NOT erase real FAIL or failed_keys!
        nl_zero = {
            "title": "ConstZero",
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [{"name": "VCC", "nodes": ["VCC", "U1A.A"]}, {"name": "Y", "nodes": ["U1A.Y"]}],
        }
        sess_p01 = self._new_sess()
        r_p01, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_zero,
                "mode": "seq",
                "cycles": 4,
                "reset_cycles": 0,
                "assertions": [
                    {"type": "output_sequence", "output": "Y", "expected": "1010"},
                    {"type": "output_sequence", "output": "Y", "expected": "0000"},
                ],
            },
            sess_p01,
        )
        self.assertFalse(r_p01["ok"], r_p01)
        self.assertTrue(sess_p01["failed_spec_keys"], f"Foil assertion MUST NOT clear failed_spec_keys! r={r_p01}")
        self.assertEqual(len(sess_p01["session_failed_obligations"]), 1)
        self.assertEqual(sess_p01["session_failed_obligations"][0]["assertion"]["expected"], "1010")
        # Follow-up without assertions MUST stay blocked (no bypass)!
        r_p01_byp, _, _ = app._execute_tool("simulate_netlist", {"mode": "seq", "cycles": 4, "reset_cycles": 0}, sess_p01)
        self.assertFalse(r_p01_byp["ok"])
        self.assertEqual(r_p01_byp["code"], "SPEC_VALIDATION_FAILED")

        # 4b) Astra P0-2: Trusted requirement X=0->1010, X=1->0000; broken constant-0 circuit run on X=0
        #     with BOTH [1010, 0000] MUST preserve genuine FAIL on executed branch 1010 even though 0000 passed!
        req_p02 = "设计电路：当 X=0 时循环输出序列 1010；当 X=1 时循环输出序列 0000。"
        nl_zero_x = {
            "title": "ConstZeroX",
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "X", "kind": "signal", "default": 0}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [{"name": "VCC", "nodes": ["VCC", "U1A.A"]}, {"name": "Y", "nodes": ["U1A.Y"]}, {"name": "X", "nodes": ["X"]}],
        }
        sess_p02 = self._new_sess(req_p02)
        r_p02, _, _ = app._execute_tool(
            "simulate_netlist",
            {
                "netlist": nl_zero_x,
                "mode": "seq",
                "cycles": 4,
                "reset_cycles": 0,
                "vectors": [{"X": 0}] * 4,
                "assertions": [
                    {"type": "output_sequence", "output": "Y", "expected": "1010"},
                    {"type": "output_sequence", "output": "Y", "expected": "0000"},
                ],
            },
            sess_p02,
        )
        self.assertFalse(r_p02["ok"], r_p02)
        self.assertTrue(sess_p02["failed_spec_keys"], r_p02)
        self.assertEqual(len(sess_p02["session_failed_obligations"]), 1)
        self.assertEqual(sess_p02["session_failed_obligations"][0]["assertion"]["expected"], "1010")

        # 4c) Astra P0-3: Same unmodified Y=X circuit fails Y=1111 under X=0; flipping X=1 MUST NOT clear obligation!
        nl_yx = {
            "title": "PassX",
            "components": [{"id": "U1A", "chip": "74HC04", "unit": "A"}, {"id": "U1B", "chip": "74HC04", "unit": "B"}],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "X", "kind": "signal", "default": 0}],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [{"name": "X", "nodes": ["X", "U1A.A"]}, {"name": "NX", "nodes": ["U1A.Y", "U1B.A"]}, {"name": "Y", "nodes": ["U1B.Y"]}],
        }
        sess_p03 = self._new_sess()
        r_p03_f, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_yx, "mode": "seq", "cycles": 4, "reset_cycles": 0, "vectors": [{"X": 0}] * 4,
             "assertions": [{"type": "output_sequence", "output": "Y", "expected": "1111"}]},
            sess_p03,
        )
        self.assertFalse(r_p03_f["ok"], r_p03_f)
        self.assertEqual(sess_p03["session_failed_obligations"][0].get("failed_run_inputs"), {"X": 0})
        r_p03_flip, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "seq", "cycles": 4, "reset_cycles": 0, "vectors": [{"X": 1}] * 4,
             "assertions": [{"type": "output_sequence", "output": "Y", "expected": "1111"}]},
            sess_p03,
        )
        self.assertFalse(r_p03_flip["ok"], "Flipping X=0->X=1 on same unmodified circuit MUST NOT clear failed obligation!")
        self.assertEqual(len(sess_p03["session_failed_obligations"]), 1)

        # 4d) Astra P2: Malformed vector elements (e.g. [1]) rejected with INVALID_PARAM_TYPE
        r_badv, _, _ = app._execute_tool("simulate_netlist", {"netlist": nl_ok, "cycles": 4, "vectors": [1, 2]}, sess_p03)
        self.assertFalse(r_badv["ok"])
        self.assertEqual(r_badv["code"], "INVALID_PARAM_TYPE")

        # 5) Astra v2 residual P0-A, P0-B, P0-C & P1-A adversarial counterexamples:
        # 5a) P0-A: Superset sequence 10110111 containing required 0110 MUST NOT be downgraded by Rule 1!
        req_p0a = "设计电路：当 X=1 时循环输出序列 0110。"
        sess_p0a = self._new_sess(req_p0a)
        r_p0a, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_zero_x, "mode": "seq", "cycles": 8, "reset_cycles": 0, "vectors": [{"X": 0}] * 8,
             "assertions": [{"type": "output_sequence", "output": "Y", "expected": "10110111"}]},
            sess_p0a,
        )
        self.assertFalse(r_p0a["ok"])
        self.assertEqual(r_p0a["spec_check"]["results"][0]["status"], "FAIL")
        self.assertTrue(sess_p0a["failed_spec_keys"])
        self.assertEqual(len(sess_p0a["session_failed_obligations"]), 1)

        # 5b) P0-B: Unrelated output Z passing 0000 MUST NOT exempt Y=1111 from recording failed_run_inputs!
        nl_yz = {
            "title": "DualOutYZ",
            "components": [
                {"id": "U1A", "chip": "74HC04", "unit": "A"},
                {"id": "U1B", "chip": "74HC04", "unit": "B"},
                {"id": "U1C", "chip": "74HC04", "unit": "C"},
            ],
            "inputs": [{"name": "CLK", "kind": "clock", "default": 0}, {"name": "X", "kind": "signal", "default": 0}],
            "outputs": [{"name": "Y", "net": "Y"}, {"name": "Z", "net": "Z"}],
            "nets": [
                {"name": "X", "nodes": ["X", "U1A.A"]},
                {"name": "NX", "nodes": ["U1A.Y", "U1B.A"]},
                {"name": "Y", "nodes": ["U1B.Y"]},
                {"name": "VCC", "nodes": ["VCC", "U1C.A"]},
                {"name": "Z", "nodes": ["U1C.Y"]},
            ],
        }
        sess_p0b = self._new_sess()
        sess_p0b["task_requirements"] = {"required_output_sequences": ["0000", "1111"]}
        r_p0b_1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_yz, "mode": "seq", "cycles": 4, "reset_cycles": 0, "vectors": [{"X": 0}] * 4,
             "assertions": [
                 {"type": "output_sequence", "output": "Z", "expected": "0000"},
                 {"type": "output_sequence", "output": "Y", "expected": "1111"},
             ]},
            sess_p0b,
        )
        self.assertFalse(r_p0b_1["ok"])
        self.assertEqual(sess_p0b["session_failed_obligations"][0].get("failed_run_inputs"), {"X": 0})
        r_p0b_2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "seq", "cycles": 4, "reset_cycles": 0, "vectors": [{"X": 1}] * 4,
             "assertions": [{"type": "output_sequence", "output": "Y", "expected": "1111"}]},
            sess_p0b,
        )
        self.assertFalse(r_p0b_2["ok"], "Passing unrelated Z MUST NOT disable Y stimulus binding!")

        # 5c) P0-C: Varying-stimulus first FAIL (X=0101) followed by constant FAIL (X=0000) MUST add X=0 to failed_run_inputs_list!
        sess_p0c = self._new_sess()
        r_c1, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_yx, "mode": "seq", "cycles": 4, "reset_cycles": 0,
             "vectors": [{"X": 0}, {"X": 1}, {"X": 0}, {"X": 1}],
             "assertions": [{"type": "output_sequence", "output": "Y", "expected": "1111"}]},
            sess_p0c,
        )
        self.assertFalse(r_c1["ok"])
        self.assertNotIn("failed_run_inputs", sess_p0c["session_failed_obligations"][0])
        r_c2, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "seq", "cycles": 4, "reset_cycles": 0, "vectors": [{"X": 0}] * 4,
             "assertions": [{"type": "output_sequence", "output": "Y", "expected": "1111"}]},
            sess_p0c,
        )
        self.assertFalse(r_c2["ok"])
        self.assertIn({"X": 0}, sess_p0c["session_failed_obligations"][0].get("failed_run_inputs_list") or [])
        r_c3, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "seq", "cycles": 4, "reset_cycles": 0, "vectors": [{"X": 1}] * 4,
             "assertions": [{"type": "output_sequence", "output": "Y", "expected": "1111"}]},
            sess_p0c,
        )
        self.assertFalse(r_c3["ok"], "Repeat FAIL constant stimulus MUST block X=1 flip on unmodified circuit!")
        # P0-C mixed-stimulus bypass: X=11110 (4 ticks X=1 match 1111 + 1 stray trailing X=0) MUST STILL STAY BLOCKED!
        r_c4, _, _ = app._execute_tool(
            "simulate_netlist",
            {"mode": "seq", "cycles": 5, "reset_cycles": 0,
             "vectors": [{"X": 1}, {"X": 1}, {"X": 1}, {"X": 1}, {"X": 0}],
             "assertions": [{"type": "output_sequence", "output": "Y", "expected": "1111"}]},
            sess_p0c,
        )
        self.assertFalse(r_c4["ok"], "Trailing stray X=0 tick outside matched window MUST NOT clear failed X=0 obligation!")
        self.assertEqual(len(sess_p0c["session_failed_obligations"]), 1)

        # 5d) P1-A: Multi-output netlist with unbound requirement clause MUST NOT graft unbound clause onto Y!
        sess_p1a = self._new_sess()
        sess_p1a["task_requirements"] = {
            "extracted_requirements": [
                {"kind": "output_sequence", "params": {"output": "Y", "expected": "1010", "when_inputs": {"X": 1}}},
                {"kind": "output_sequence", "params": {"expected": "0101", "when_inputs": {"X": 0}}},  # unbound output!
            ]
        }
        r_p1a, _, _ = app._execute_tool(
            "simulate_netlist",
            {"netlist": nl_yz, "mode": "seq", "cycles": 4, "reset_cycles": 0, "vectors": [{"X": 0}] * 4,
             "assertions": [{"type": "output_sequence", "output": "Y", "expected": "1010"}]},
            sess_p1a,
        )
        self.assertFalse(r_p1a["ok"])
        comb_a = ((r_p1a.get("suggested_retry") or {}).get("combined_run") or {}).get("assertions") or []
        self.assertEqual([a["expected"] for a in comb_a], ["1010"], comb_a)

    def test_p0_1_and_p0_5_failed_sim_streak_initial_high_and_extended_window(self):
        mk_sse = TestRound12RuntimeControls._make_sse_response
        sess = self._new_sess()
        nl_brk = self._make_exp6_netlist(en_net="VCC")
        app._execute_tool("patch_netlist", {
            "add_components": nl_brk["components"], "add_inputs": nl_brk["inputs"],
            "add_outputs": nl_brk["outputs"], "connect": nl_brk["nets"], "auto_sim": False,
        }, sess)
        # 3 consecutive non-duplicate failed simulate_netlist calls under EMPTY (different cycles 8/9/10)
        # MUST NOT reset actionable_empty_think_streak as 'fresh readonly'!
        # Round 3 wakes up with high (step 1) and ONLY calls get_netlist_state -> window extends to cover R4 & R5!
        replies = [
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": f"s{i}", "function": {"name": "simulate_netlist", "arguments": json.dumps({"cycles": 8 + i, "reset_cycles": 0, "assertions": [{"type": "output_sequence", "output": "Y", "expected": "01100011"}]})}}])
            for i in range(3)
        ] + [
            mk_sse(reasoning="检查网表确认 U2.E_N 接到了 VCC。", reasoning_tokens=45, tool_calls=[{"index": 0, "id": "gn1", "function": {"name": "get_netlist_state", "arguments": '{"include_nets":true}'}}]),
            mk_sse(reasoning="把 U2.E_N 移回 GND。", reasoning_tokens=40, tool_calls=[{"index": 0, "id": "fx1", "function": {"name": "patch_netlist", "arguments": json.dumps({"move_pins": [{"pin": "U2.E_N", "from": "VCC", "to": "GND"}], "auto_sim": False})}}]),
            mk_sse(reasoning="重跑仿真验收。", reasoning_tokens=35, tool_calls=[{"index": 0, "id": "ok1", "function": {"name": "simulate_netlist", "arguments": json.dumps({"cycles": 10, "reset_cycles": 0, "vectors": [{"x": 0}] * 10, "assertions": [{"type": "output_sequence", "output": "Y", "expected": "01100011"}]})}}]),
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "rd1", "function": {"name": "render_schematic", "arguments": "{}"}}]),
            mk_sse(content="已修复 U2.E_N 并通过仿真与出图。", reasoning="", reasoning_tokens=1),
        ]
        run, _ = TestRound12RuntimeControls._run_worker(self, sess=sess, user_message="继续修电路", replies=replies, reasoning_effort="auto")
        self.assertEqual(run["status"], "completed", run.get("error"))
        tel = sess["round_telemetry"]
        self.assertEqual([t["actionable_empty_think_streak"] for t in tel[:3]], [1, 2, 3], tel[:4])
        # R3 (inspect) -> R4 (patch) -> R5 (verify SPEC_PASS) all stay high (extended 3-round window), then R6 drops to low!
        self.assertEqual([tel[i]["api_effort"] for i in (3, 4, 5, 6)], ["high", "high", "high", "low"], tel)
        self.assertEqual(sess["agent_health"]["empty_think_deep_borrows"], 3)

        # Astra P1-5: Non-zero failure streak is FROZEN (neither incremented nor wiped) by healthy unasserted SIM_COMPLETED!
        sess_sim_ok = self._new_sess()
        nl_good = self._make_exp6_netlist(en_net="GND")
        app._execute_tool("patch_netlist", {
            "add_components": nl_good["components"], "add_inputs": nl_good["inputs"],
            "add_outputs": nl_good["outputs"], "connect": nl_good["nets"], "auto_sim": False,
        }, sess_sim_ok)
        sim_ok_replies = [
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "ef1", "function": {"name": "patch_netlist", "arguments": json.dumps({"connect": [{"net": "Y", "nodes": ["NoSuch.Q"]}]})}}]),
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "hs0", "function": {"name": "simulate_netlist", "arguments": json.dumps({"cycles": 8, "reset_cycles": 0})}}]),
            mk_sse(reasoning="", reasoning_tokens=1, tool_calls=[{"index": 0, "id": "hs1", "function": {"name": "simulate_netlist", "arguments": json.dumps({"cycles": 9, "reset_cycles": 0})}}]),
            mk_sse(content="基础仿真已完成。", reasoning="", reasoning_tokens=1),
        ]
        TestRound12RuntimeControls._run_worker(self, sess=sess_sim_ok, user_message="继续仿真", replies=sim_ok_replies, reasoning_effort="auto")
        tel_hs = sess_sim_ok["round_telemetry"]
        self.assertEqual([t["actionable_empty_think_streak"] for t in tel_hs[:3]], [1, 1, 1], tel_hs)
        self.assertEqual(sess_sim_ok["agent_health"]["empty_think_deep_borrows"], 0)

        # Initial design high triggers on genuine build task on fresh board (rev=0), NOT on casual chat "你好",
        # and persists across empty-board turns (P1-6)
        sess_b = self._new_sess()
        b_replies = [
            mk_sse(reasoning="先查芯片引脚。", reasoning_tokens=30, tool_calls=[{"index": 0, "id": "lk", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC161"]}'}}]),
            mk_sse(reasoning="搭建主体网表。", reasoning_tokens=50, tool_calls=[{"index": 0, "id": "p1", "function": {"name": "patch_netlist", "arguments": json.dumps({"title": "T", "add_components": [{"id": "U1", "chip": "74HC161"}], "auto_sim": False})}}]),
            mk_sse(content="已放好 U1。", reasoning="", reasoning_tokens=1),
        ]
        TestRound12RuntimeControls._run_worker(self, sess=sess_b, user_message="设计一个可控序列信号发生器", replies=b_replies, reasoning_effort="auto")
        tel_b = sess_b["round_telemetry"]
        self.assertEqual([tel_b[0]["api_effort"], tel_b[1]["api_effort"], tel_b[2]["api_effort"]], ["high", "high", "low"], tel_b)
        self.assertTrue(tel_b[0]["initial_design_high"])
        self.assertTrue(tel_b[1]["initial_design_high"])
        self.assertFalse(tel_b[2]["initial_design_high"])
        self.assertEqual(sess_b["agent_health"]["empty_think_deep_borrows"], 0)

        # P1-B: Steer BUILD -> QA/ANALYZE_ONLY cancels initial_design_high on the next round!
        sess_stq = self._new_sess()
        stq_replies = [
            mk_sse(reasoning="先查74HC161。", reasoning_tokens=20, tool_calls=[{"index": 0, "id": "lkq", "function": {"name": "lookup_chip", "arguments": '{"queries":["74HC161"]}'}}]),
            mk_sse(content="好的，已停止搭建，以下是 74HC161 原理说明。", reasoning="", reasoning_tokens=1),
        ]
        orig_exec = app._execute_tool
        def _exec_with_steer(name, args, s_obj, *a, **kw):
            res = orig_exec(name, args, s_obj, *a, **kw)
            if name == "lookup_chip" and s_obj is sess_stq:
                rid = s_obj.get("active_run_id")
                r_obj = app._RUNS.get(rid) if rid else None
                if r_obj is not None:
                    with r_obj["state_lock"]:
                        r_obj["steer_queue"].append({"message": "停止设计，只解释74HC161原理", "attachments": [], "client_msg_id": "st1"})
            return res
        with patch.object(app, "_execute_tool", side_effect=_exec_with_steer):
            run_stq, _ = TestRound12RuntimeControls._run_worker(self, sess=sess_stq, user_message="设计一个可控序列信号发生器", replies=stq_replies, reasoning_effort="auto")
        self.assertEqual(run_stq["status"], "completed", run_stq.get("error"))
        tel_stq = sess_stq["round_telemetry"]
        self.assertEqual(tel_stq[0]["api_effort"], "high")
        self.assertTrue(tel_stq[0]["initial_design_high"])
        self.assertEqual(tel_stq[1]["api_effort"], "low")
        self.assertFalse(tel_stq[1]["initial_design_high"])


class TestSvgRoutingSwitchAndFactCardUI(unittest.TestCase):
    """Regression checks for single-vc zero-dangling SVG routing, SW symbol/placement, and fact card styling."""

    @staticmethod
    def _find_dangling_endpoints(netlist: dict) -> list[tuple[str, tuple[float, float]]]:
        nodes, signal_nets, power_pins, _bom = svg_renderer._build_scene(netlist)
        cols = svg_renderer._assign_columns_and_rows(nodes, signal_nets)
        segs, _juncs, _labels, *_ = svg_renderer._route_schematic(
            cols, nodes, signal_nets, power_pins, svg_renderer._THEMES["light"]
        )
        pin_pts = {
            (round(p.world_x, 1), round(p.world_y, 1))
            for n in nodes.values()
            for p in n.pins.values()
        }
        by_net: dict[str, list] = {}
        for s in segs:
            by_net.setdefault(s.net, []).append(s)
        dangling: list[tuple[str, tuple[float, float]]] = []
        for net, nsegs in by_net.items():
            for i, s in enumerate(nsegs):
                for ex, ey in ((s.x1, s.y1), (s.x2, s.y2)):
                    ep = (round(ex, 1), round(ey, 1))
                    if ep in pin_pts:
                        continue
                    touched = False
                    for j, o in enumerate(nsegs):
                        if i == j:
                            continue
                        if o.is_horiz and abs(o.y1 - ey) < 0.6 and o.x1 - 0.6 <= ex <= o.x2 + 0.6:
                            touched = True
                            break
                        if o.is_vert and abs(o.x1 - ex) < 0.6 and o.y1 - 0.6 <= ey <= o.y2 + 0.6:
                            touched = True
                            break
                    if not touched:
                        dangling.append((net, ep))
        return dangling

    def test_single_vc_bottom_and_clock_nets_have_no_dangling_tails_or_overlap(self):
        exp6_nl = {
            "title": "可控计数型序列信号发生器",
            "components": [
                {"id": "U1", "chip": "74HC161", "unit": "A", "label": "CNT", "value": ""},
                {"id": "U2", "chip": "74HC151", "unit": "A", "label": "SEL_X0", "value": ""},
                {"id": "U3", "chip": "74HC151", "unit": "A", "label": "SEL_X1", "value": ""},
                {"id": "U4A", "chip": "74HC125", "unit": "A", "label": "BUF_X0", "value": ""},
                {"id": "U5A", "chip": "74HC126", "unit": "A", "label": "BUF_X1", "value": ""},
            ],
            "inputs": [
                {"name": "CLK", "kind": "clock", "default": 0},
                {"name": "X", "kind": "signal", "default": 0},
            ],
            "outputs": [{"name": "Y", "net": "Y"}],
            "nets": [
                {"name": "CLK", "nodes": ["U1.CLK", "CLK"]},
                {"name": "X", "nodes": ["U4A.OE_N", "U5A.OE", "X"]},
                {"name": "VCC", "nodes": ["VCC", "U1.CLR_N", "U1.LD_N", "U1.ENP", "U1.ENT", "U2.I1", "U2.I2", "U2.I6", "U2.I7", "U3.I0", "U3.I1", "U3.I4", "U3.I6"]},
                {"name": "GND", "nodes": ["GND", "U1.D0", "U1.D1", "U1.D2", "U1.D3", "U2.E_N", "U3.E_N", "U2.I0", "U2.I3", "U2.I4", "U2.I5", "U3.I2", "U3.I3", "U3.I5", "U3.I7"]},
                {"name": "SEL0", "nodes": ["U1.Q0", "U2.S0", "U3.S0"]},
                {"name": "SEL1", "nodes": ["U1.Q1", "U2.S1", "U3.S1"]},
                {"name": "SEL2", "nodes": ["U1.Q2", "U2.S2", "U3.S2"]},
                {"name": "MID_X0", "nodes": ["U2.Y", "U4A.A"]},
                {"name": "MID_X1", "nodes": ["U3.Y", "U5A.A"]},
                {"name": "Y", "nodes": ["U4A.Y", "U5A.Y"]},
            ],
        }
        self.assertEqual(self._find_dangling_endpoints(exp6_nl), [])
        svg = svg_renderer.render_schematic_svg(exp6_nl, erc_result={"ok": True, "errors": [], "warnings": []}, theme="light")
        self.assertEqual(svg_renderer.audit_svg_text_overlaps(svg), [])
        # Verify VCC & GND left mini-buses on U2 do not share identical X coordinate
        vcc_col = svg_renderer._THEMES["light"]["vcc"]
        gnd_col = svg_renderer._THEMES["light"]["gnd"]
        self.assertIn(f'stroke="{vcc_col}"', svg)
        self.assertIn(f'stroke="{gnd_col}"', svg)

    def test_switch_placed_on_input_side_with_connected_spdt_symbol_and_no_bogus_gate_power_pins(self):
        rs_nl = {
            "title": "RS触发器开关消抖",
            "components": [
                {"id": "U1A", "chip": "74HC00", "unit": "A", "label": "SET_NAND", "value": ""},
                {"id": "U1B", "chip": "74HC00", "unit": "B", "label": "RESET_NAND", "value": ""},
                {"id": "SW1", "chip": "SW", "unit": "A", "label": "S", "value": ""},
                {"id": "SW2", "chip": "SW", "unit": "A", "label": "R", "value": ""},
            ],
            "inputs": [
                {"name": "S_N", "kind": "signal", "default": 1},
                {"name": "R_N", "kind": "signal", "default": 1},
            ],
            "outputs": [{"name": "Q", "net": "Q"}, {"name": "Q_N", "net": "Q_N"}],
            "nets": [
                {"name": "Q", "nodes": ["U1A.Y", "U1B.B"]},
                {"name": "Q_N", "nodes": ["U1B.Y", "U1A.B"]},
                {"name": "S_N", "nodes": ["S_N", "U1A.A", "SW1.OUT"]},
                {"name": "R_N", "nodes": ["R_N", "U1B.A", "SW2.OUT"]},
                {"name": "VCC", "nodes": ["VCC", "U1A.VCC", "U1B.VCC"]},
                {"name": "GND", "nodes": ["GND", "U1A.GND", "U1B.GND"]},
            ],
        }
        nodes, signal_nets, _power_pins, _bom = svg_renderer._build_scene(rs_nl)
        cols = svg_renderer._assign_columns_and_rows(nodes, signal_nets)
        self.assertLess(nodes["SW1"].col, nodes["U1A"].col)
        self.assertLess(nodes["SW2"].col, nodes["U1B"].col)
        # Explicit package power pins U1A.VCC / U1A.GND must not be synthesized as extra gate signal pins
        self.assertNotIn("VCC", nodes["U1A"].pins)
        self.assertNotIn("GND", nodes["U1A"].pins)
        self.assertEqual(self._find_dangling_endpoints(rs_nl), [])
        svg = svg_renderer.render_schematic_svg(rs_nl, erc_result={"ok": True, "errors": [], "warnings": []}, theme="light")
        self.assertEqual(svg_renderer.audit_svg_text_overlaps(svg), [])
        self.assertIn("SW1(S)", svg)
        self.assertIn("SW2(R)", svg)

    def test_frontend_fact_card_styles_and_css_integrity(self):
        html_path = Path(__file__).resolve().parent.parent / "web" / "index.html"
        html_txt = html_path.read_text(encoding="utf-8")
        self.assertIn("function _renderFactCardHtml(", html_txt)
        self.assertIn("【系统自动核验事实卡", html_txt)
        for cls in (".fact-card", ".fact-card.is-pass", ".fact-card.is-warn", ".fact-card.is-fail", ".fact-card-head", ".fact-card-key"):
            self.assertIn(cls, html_txt)
        style_m = re.search(r"<style>([\s\S]*?)</style>", html_txt)
        self.assertIsNotNone(style_m)
        css = style_m.group(1)
        self.assertEqual(css.count("{"), css.count("}"), "Unbalanced braces in <style>")
        defined_vars = set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", css))
        used_vars = set(re.findall(r"var\(\s*(--[a-zA-Z0-9_-]+)", css))
        self.assertEqual(sorted(used_vars - defined_vars), [], "Undefined CSS custom properties found")


if __name__ == "__main__":
    unittest.main(verbosity=2)
