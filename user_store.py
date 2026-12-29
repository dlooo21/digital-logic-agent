"""Persistent offline user data store for Digital Logic Agent.

Stores user-extensible data cleanly under `<user_data_dir>/data/`
without ever modifying built-in Python source files:
  - data/custom_chips.json     : user-defined custom IC / peripheral definitions
  - data/inventory.json        : per-chip physical package quantity limits
  - data/chip_notes.json       : user-approved & pending learned pitfall notes
  - data/custom_templates.json : user-imported lab templates (JSON / Markdown)
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any

import runtime_config

APP_DIR = runtime_config.resolve_app_dir()
USER_BASE_DIR = runtime_config.resolve_user_base_dir(APP_DIR)
DATA_DIR = USER_BASE_DIR / "data"
CUSTOM_CHIPS_FILE = DATA_DIR / "custom_chips.json"
INVENTORY_FILE = DATA_DIR / "inventory.json"
CHIP_NOTES_FILE = DATA_DIR / "chip_notes.json"
CUSTOM_TEMPLATES_FILE = DATA_DIR / "custom_templates.json"

DEFAULT_IC_LIMIT = 2
DEFAULT_SEG7_LIMIT = 4
UNLIMITED_PERIPHERALS = frozenset({"RES", "LED", "SW", "PULLUP"})
SESSION_ALL_IC_KEY = "__ALL_IC__"
MAX_NOTES_PER_CHIP = 4
MAX_NOTE_CHARS = 120

_STORE_LOCK = threading.RLock()
_REGISTRY_REV = 1
_JSON_CACHE: dict[Path, tuple[int, int, Any]] = {}


def get_registry_rev() -> int:
    with _STORE_LOCK:
        return _REGISTRY_REV


def _bump_rev() -> int:
    global _REGISTRY_REV
    _REGISTRY_REV += 1
    return _REGISTRY_REV


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        _JSON_CACHE.pop(path, None)
        return copy.deepcopy(default)
    try:
        st = path.stat()
        sig = (st.st_mtime_ns, st.st_size)
        cached = _JSON_CACHE.get(path)
        if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
            return copy.deepcopy(cached[2])
        data = json.loads(path.read_text(encoding="utf-8"))
        _JSON_CACHE[path] = (sig[0], sig[1], data)
        return copy.deepcopy(data)
    except Exception:
        return copy.deepcopy(default)


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp.{uuid.uuid4().hex[:6]}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    _JSON_CACHE.pop(path, None)


# ---------------------------------------------------------------------------
# 1. Per-Chip Physical Inventory Limits
# ---------------------------------------------------------------------------
def default_limit_for_chip(chip: dict[str, Any]) -> int | None:
    """Return default physical package limit: None = unlimited, int >= 0 = max packages."""
    name = str(chip.get("name") or "").upper()
    if name in UNLIMITED_PERIPHERALS:
        return None
    if name in ("SEG7_CC", "SEG7_CA"):
        return DEFAULT_SEG7_LIMIT
    if str(chip.get("category") or "").lower() == "peripheral":
        return None
    return DEFAULT_IC_LIMIT


def load_inventory_overrides() -> dict[str, int | None]:
    with _STORE_LOCK:
        raw = _read_json(INVENTORY_FILE, {})
        if not isinstance(raw, dict):
            return {}
        out: dict[str, int | None] = {}
        for k, v in raw.items():
            cname = str(k).strip().upper()
            if not cname:
                continue
            if v is None or v == "" or v == -1:
                out[cname] = None
            else:
                try:
                    iv = int(v)
                    out[cname] = None if iv < 0 else iv
                except (TypeError, ValueError):
                    continue
        return out


def get_inventory_map(all_chips: list[dict[str, Any]]) -> dict[str, int | None]:
    """Return effective global physical package limit per canonical chip name."""
    overrides = load_inventory_overrides()
    eff: dict[str, int | None] = {}
    for ch in all_chips:
        cname = str(ch.get("name") or "")
        if not cname:
            continue
        key = cname.upper()
        if key in overrides:
            eff[cname] = overrides[key]
        else:
            eff[cname] = default_limit_for_chip(ch)
    return eff


def resolve_effective_inventory(
    all_chips: list[dict[str, Any]],
    session_overrides: dict[str, int | None] | None = None,
) -> dict[str, int | None]:
    """Resolve effective limits: per-chip session override > session __ALL_IC__ > global inventory.json > defaults."""
    eff = get_inventory_map(all_chips)
    if not isinstance(session_overrides, dict) or not session_overrides:
        return eff

    norm_ov: dict[str, int | None] = {}
    for k, v in session_overrides.items():
        ku = str(k or "").strip().upper()
        if not ku:
            continue
        if v is None or v == "":
            norm_ov[ku] = None
        else:
            try:
                iv = int(v)
                norm_ov[ku] = None if iv < 0 else iv
            except (TypeError, ValueError):
                continue

    has_all_ic = SESSION_ALL_IC_KEY in norm_ov
    all_ic_val = norm_ov.get(SESSION_ALL_IC_KEY)
    for ch in all_chips:
        cname = str(ch.get("name") or "")
        if not cname:
            continue
        cu = cname.upper()
        if cu in norm_ov:
            eff[cname] = norm_ov[cu]
        elif has_all_ic:
            if all_ic_val is None:
                eff[cname] = None
            elif default_limit_for_chip(ch) is not None:
                eff[cname] = all_ic_val
    return eff


def format_inventory_overrides(session_overrides: dict[str, int | None] | None) -> str:
    """Format active session inventory overrides as a concise Chinese summary."""
    if not isinstance(session_overrides, dict) or not session_overrides:
        return ""
    parts: list[str] = []
    if SESSION_ALL_IC_KEY in session_overrides:
        v = session_overrides[SESSION_ALL_IC_KEY]
        parts.append("所有芯片不限片数" if v is None else f"所有 IC 默认限 {v} 片")
    for k, v in sorted(session_overrides.items()):
        if str(k).upper() == SESSION_ALL_IC_KEY:
            continue
        if v is None:
            parts.append(f"{k} 不限")
        elif v == 0:
            parts.append(f"{k} 禁用(0片)")
        else:
            parts.append(f"{k} 限 {v} 片")
    return "、".join(parts)


def set_inventory_limits(updates: dict[str, Any]) -> dict[str, int | None]:
    """Persist one or more per-chip package limits (None / '' / -1 = unlimited, 0 = unavailable, N = max N)."""
    if not isinstance(updates, dict):
        raise ValueError("inventory updates must be a JSON object")
    with _STORE_LOCK:
        cur = load_inventory_overrides()
        for k, v in updates.items():
            cname = str(k).strip().upper()
            if not cname:
                continue
            if v is None or v == "" or str(v).strip().lower() in ("inf", "unlimited", "不限"):
                cur[cname] = None
            else:
                iv = int(v)
                if iv < 0:
                    cur[cname] = None
                elif iv > 999:
                    raise ValueError(f"{cname} 库存上限不能超过 999")
                else:
                    cur[cname] = iv
        _atomic_write_json(INVENTORY_FILE, cur)
        _bump_rev()
        return cur


def reset_inventory_limits() -> None:
    with _STORE_LOCK:
        if INVENTORY_FILE.is_file():
            INVENTORY_FILE.unlink()
        _bump_rev()


# ---------------------------------------------------------------------------
# 2. Custom Chips Registry (Overlay)
# ---------------------------------------------------------------------------
_VALID_DIRS = frozenset({"in", "out", "inout", "pwr", "gnd", "passive"})
_VALID_OUTPUT_TYPES = frozenset({"totem", "open_drain", "tristate", "passive"})
_VALID_SYMBOL_TYPES = frozenset({
    "ic_box", "nand", "and", "or", "nor", "xor", "not", "buf", "tristate",
    "dff", "led", "res", "pullup", "seg7", "sw", "mosfet",
})
_VALID_CATEGORIES = frozenset({
    "gate", "buffer", "decoder", "mux", "ff", "counter", "shift",
    "latch", "mosfet", "peripheral", "custom",
})


def validate_custom_chip(raw: dict[str, Any], builtin_names: set[str]) -> dict[str, Any]:
    """Validate and normalize a user-defined custom chip specification."""
    if not isinstance(raw, dict):
        raise ValueError("自定义芯片定义必须是 JSON 对象")
    name = str(raw.get("name") or "").strip()
    if not name or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_+-]{0,31}$", name):
        raise ValueError("芯片型号 name 仅允许字母/数字/下划线/+/-（1~32字符）")
    if name.upper() in {b.upper() for b in builtin_names}:
        raise ValueError(f"不能覆盖内置芯片 '{name}'，请使用新型号名称")

    pkg = int(raw.get("package_pins") or 0)
    if pkg < 2 or pkg > 64:
        raise ValueError(f"封装引脚数 package_pins 必须在 2..64 之间，实际为 {pkg}")

    vcc_pin = raw.get("vcc_pin")
    gnd_pin = raw.get("gnd_pin")
    if vcc_pin is not None and vcc_pin != "":
        vcc_pin = int(vcc_pin)
        if not (1 <= vcc_pin <= pkg):
            raise ValueError(f"vcc_pin={vcc_pin} 超出封装范围 1..{pkg}")
    else:
        vcc_pin = None
    if gnd_pin is not None and gnd_pin != "":
        gnd_pin = int(gnd_pin)
        if not (1 <= gnd_pin <= pkg):
            raise ValueError(f"gnd_pin={gnd_pin} 超出封装范围 1..{pkg}")
    else:
        gnd_pin = None
    if vcc_pin is not None and gnd_pin is not None and vcc_pin == gnd_pin:
        raise ValueError("vcc_pin 与 gnd_pin 不能是同一物理引脚")

    category = str(raw.get("category") or "custom").strip().lower()
    if category not in _VALID_CATEGORIES:
        category = "custom"
    output_type = str(raw.get("output_type") or "totem").strip().lower()
    if output_type not in _VALID_OUTPUT_TYPES:
        raise ValueError(f"不支持的 output_type: {output_type}")
    symbol_type = str(raw.get("symbol_type") or "ic_box").strip().lower()
    if symbol_type not in _VALID_SYMBOL_TYPES:
        symbol_type = "ic_box"

    raw_units = raw.get("units")
    if not isinstance(raw_units, dict) or not raw_units:
        raise ValueError("units 必须是非空对象，例如 {'A': {'A': {'pin': 1, 'dir': 'in'}, 'Y': {'pin': 2, 'dir': 'out'}}}")

    used_pins: dict[int, str] = {}
    if vcc_pin is not None:
        used_pins[vcc_pin] = "VCC"
    if gnd_pin is not None:
        used_pins[gnd_pin] = "GND"

    norm_units: dict[str, dict[str, dict[str, Any]]] = {}
    for uid, pins in raw_units.items():
        u_key = str(uid).strip().upper() or "A"
        if not isinstance(pins, dict) or not pins:
            raise ValueError(f"单元 {u_key} 引脚定义不能为空")
        norm_pins: dict[str, dict[str, Any]] = {}
        for pname, pinfo in pins.items():
            pn = str(pname).strip()
            if not pn or not isinstance(pinfo, dict):
                raise ValueError(f"单元 {u_key} 的引脚 {pname!r} 格式无效")
            pnum = int(pinfo.get("pin") or 0)
            if not (1 <= pnum <= pkg):
                raise ValueError(f"引脚 {u_key}.{pn} 物理脚号 {pnum} 超出 1..{pkg}")
            if pnum in used_pins:
                raise ValueError(f"物理引脚 {pnum} 重复分配给 {used_pins[pnum]} 与 {u_key}.{pn}")
            used_pins[pnum] = f"{u_key}.{pn}"
            pdir = str(pinfo.get("dir") or "in").strip().lower()
            if pdir not in _VALID_DIRS:
                raise ValueError(f"引脚 {u_key}.{pn} 的方向 dir={pdir!r} 无效")
            norm_pins[pn] = {
                "pin": pnum,
                "dir": pdir,
                "active": str(pinfo.get("active") or "high").strip().lower(),
                "side": str(pinfo.get("side") or ("right" if pdir == "out" else "left")).strip().lower(),
                "desc": str(pinfo.get("desc") or "").strip()[:80],
            }
        norm_units[u_key] = norm_pins

    aliases = [str(a).strip() for a in (raw.get("aliases") or []) if str(a).strip()][:12]
    gotchas = [str(g).strip()[:160] for g in (raw.get("gotchas") or []) if str(g).strip()][:8]

    # Optional declarative combinational truth table (never arbitrary Python code!)
    truth_table = raw.get("truth_table")
    sim_capability = "pinout_only"
    clean_tt: list[dict[str, dict[str, int]]] | None = None
    if isinstance(truth_table, list) and truth_table:
        if len(truth_table) > 256:
            raise ValueError("声明式真值表最多支持 256 行")
        clean_tt = []
        for row in truth_table:
            if not isinstance(row, dict) or not isinstance(row.get("in"), dict) or not isinstance(row.get("out"), dict):
                raise ValueError("真值表每行必须是 {'in': {...}, 'out': {...}}")
            r_in = {str(k): int(v) for k, v in row["in"].items()}
            r_out = {str(k): int(v) for k, v in row["out"].items()}
            clean_tt.append({"in": r_in, "out": r_out})
        sim_capability = "truth_table"

    cleaned: dict[str, Any] = {
        "name": name,
        "aliases": aliases,
        "category": category,
        "package_pins": pkg,
        "vcc_pin": vcc_pin,
        "gnd_pin": gnd_pin,
        "symbol_type": symbol_type,
        "output_type": output_type,
        "units": norm_units,
        "function_summary": str(raw.get("function_summary") or f"用户自定义器件 {name}").strip()[:120],
        "gotchas": gotchas,
        "custom": True,
        "sim_capability": sim_capability,
    }
    if clean_tt is not None:
        cleaned["truth_table"] = clean_tt
    return cleaned


def load_custom_chips() -> dict[str, dict[str, Any]]:
    with _STORE_LOCK:
        raw = _read_json(CUSTOM_CHIPS_FILE, {})
        if not isinstance(raw, dict):
            return {}
        return {str(k): copy.deepcopy(v) for k, v in raw.items() if isinstance(v, dict)}


def save_custom_chip(raw_chip: dict[str, Any], builtin_names: set[str]) -> dict[str, Any]:
    cleaned = validate_custom_chip(raw_chip, builtin_names)
    with _STORE_LOCK:
        cur = load_custom_chips()
        cur[cleaned["name"]] = cleaned
        _atomic_write_json(CUSTOM_CHIPS_FILE, cur)
        _bump_rev()
    return cleaned


def delete_custom_chip(chip_name: str) -> bool:
    target = str(chip_name or "").strip()
    if not target:
        return False
    with _STORE_LOCK:
        cur = load_custom_chips()
        matched = next((k for k in cur if k.upper() == target.upper()), None)
        if matched is None:
            return False
        cur.pop(matched, None)
        _atomic_write_json(CUSTOM_CHIPS_FILE, cur)
        _bump_rev()
        return True


# ---------------------------------------------------------------------------
# 3. Learned Chip Pitfall Notes (Bounded, User-Approved Overlay)
# ---------------------------------------------------------------------------
def load_all_chip_notes() -> dict[str, list[dict[str, Any]]]:
    with _STORE_LOCK:
        raw = _read_json(CHIP_NOTES_FILE, {})
        if not isinstance(raw, dict):
            return {}
        out: dict[str, list[dict[str, Any]]] = {}
        for k, v in raw.items():
            if isinstance(v, list):
                out[str(k)] = [copy.deepcopy(x) for x in v if isinstance(x, dict) and str(x.get("text") or "").strip()]
        return out


def get_approved_notes_for_chip(chip_name: str) -> list[str]:
    all_notes = load_all_chip_notes()
    target = str(chip_name or "").strip().upper()
    for k, items in all_notes.items():
        if k.upper() == target:
            return [str(n["text"]) for n in items if n.get("status") == "approved"][:MAX_NOTES_PER_CHIP]
    return []


def add_chip_note(
    chip_name: str,
    text: str,
    *,
    source: str = "user",
    status: str = "approved",
    reason: str = "",
) -> dict[str, Any]:
    cname = str(chip_name or "").strip()
    note_txt = re.sub(r"\s+", " ", str(text or "").strip())
    if not cname:
        raise ValueError("chip_name 不能为空")
    if not note_txt:
        raise ValueError("笔记内容不能为空")
    if len(note_txt) > MAX_NOTE_CHARS:
        note_txt = note_txt[:MAX_NOTE_CHARS].rstrip() + "…"

    st = "approved" if status == "approved" else "pending"
    with _STORE_LOCK:
        all_notes = load_all_chip_notes()
        bucket_key = next((k for k in all_notes if k.upper() == cname.upper()), cname)
        items = all_notes.get(bucket_key, [])
        # Deduplicate exact/normalized text
        for existing in items:
            if existing.get("text", "").strip().lower() == note_txt.lower():
                if st == "approved" and existing.get("status") != "approved":
                    existing["status"] = "approved"
                    _atomic_write_json(CHIP_NOTES_FILE, all_notes)
                    _bump_rev()
                return copy.deepcopy(existing)

        approved_cnt = sum(1 for x in items if x.get("status") == "approved")
        if st == "approved" and approved_cnt >= MAX_NOTES_PER_CHIP:
            raise ValueError(f"{bucket_key} 最多保留 {MAX_NOTES_PER_CHIP} 条已采纳避坑笔记，请先删除旧条再添加。")
        pending_cnt = sum(1 for x in items if x.get("status") == "pending")
        if st == "pending" and pending_cnt >= MAX_NOTES_PER_CHIP:
            # Drop oldest pending proposal to keep queue bounded
            for idx, x in enumerate(items):
                if x.get("status") == "pending":
                    items.pop(idx)
                    break

        entry = {
            "id": "n_" + uuid.uuid4().hex[:8],
            "chip": bucket_key,
            "text": note_txt,
            "status": st,
            "source": "user" if source == "user" else "agent",
            "reason": str(reason or "").strip()[:140],
            "created_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
        items.append(entry)
        all_notes[bucket_key] = items
        _atomic_write_json(CHIP_NOTES_FILE, all_notes)
        _bump_rev()
        return copy.deepcopy(entry)


def approve_chip_note(chip_name: str, note_id: str) -> dict[str, Any]:
    with _STORE_LOCK:
        all_notes = load_all_chip_notes()
        bucket_key = next((k for k in all_notes if k.upper() == str(chip_name or "").strip().upper()), None)
        if bucket_key is None:
            raise ValueError("未找到对应芯片笔记")
        items = all_notes[bucket_key]
        approved_cnt = sum(1 for x in items if x.get("status") == "approved")
        for x in items:
            if x.get("id") == note_id:
                if x.get("status") != "approved" and approved_cnt >= MAX_NOTES_PER_CHIP:
                    raise ValueError(f"{bucket_key} 最多保留 {MAX_NOTES_PER_CHIP} 条已采纳笔记，请先删一条再采纳。")
                x["status"] = "approved"
                _atomic_write_json(CHIP_NOTES_FILE, all_notes)
                _bump_rev()
                return copy.deepcopy(x)
        raise ValueError("未找到指定笔记 ID")


def delete_chip_note(chip_name: str, note_id: str) -> bool:
    with _STORE_LOCK:
        all_notes = load_all_chip_notes()
        bucket_key = next((k for k in all_notes if k.upper() == str(chip_name or "").strip().upper()), None)
        if bucket_key is None:
            return False
        before = len(all_notes[bucket_key])
        all_notes[bucket_key] = [x for x in all_notes[bucket_key] if x.get("id") != note_id]
        if len(all_notes[bucket_key]) == before:
            return False
        if not all_notes[bucket_key]:
            all_notes.pop(bucket_key, None)
        _atomic_write_json(CHIP_NOTES_FILE, all_notes)
        _bump_rev()
        return True


# ---------------------------------------------------------------------------
# 4. User-Importable Lab Templates (JSON / Markdown / Plain Text)
# ---------------------------------------------------------------------------
def load_custom_templates() -> list[dict[str, Any]]:
    with _STORE_LOCK:
        raw = _read_json(CUSTOM_TEMPLATES_FILE, [])
        if not isinstance(raw, list):
            return []
        return [copy.deepcopy(x) for x in raw if isinstance(x, dict) and str(x.get("name") or "").strip()]


def _normalize_template(raw: dict[str, Any]) -> dict[str, Any]:
    name = str(raw.get("name") or "").strip()[:80]
    summary = str(raw.get("summary") or "").strip()[:600]
    if not name or not summary:
        raise ValueError("模板必须包含 name（名称）与 summary（实验要求说明）")
    raw_id = str(raw.get("id") or "").strip()
    tid = re.sub(r"[^A-Za-z0-9_-]+", "_", raw_id).strip("_")[:40] if raw_id else ""
    if not tid or tid.startswith("exp") or tid == "bonus_lfsr":
        tid = "custom_" + uuid.uuid4().hex[:8]
    chips_raw = raw.get("chips") or []
    if isinstance(chips_raw, str):
        chips_list = [c.strip() for c in re.split(r"[,;，、\s]+", chips_raw) if c.strip()]
    elif isinstance(chips_raw, list):
        chips_list = [str(c).strip() for c in chips_raw if str(c).strip()]
    else:
        chips_list = []
    return {
        "id": tid,
        "name": name,
        "chips": chips_list[:20],
        "summary": summary,
        "convention": str(raw.get("convention") or "").strip()[:500],
        "custom": True,
        "created_at": str(raw.get("created_at") or dt.datetime.now().isoformat(timespec="seconds")),
    }


def save_custom_template(raw: dict[str, Any]) -> dict[str, Any]:
    tpl = _normalize_template(raw)
    with _STORE_LOCK:
        items = load_custom_templates()
        replaced = False
        for i, x in enumerate(items):
            if x.get("id") == tpl["id"]:
                items[i] = tpl
                replaced = True
                break
        if not replaced:
            items.append(tpl)
        _atomic_write_json(CUSTOM_TEMPLATES_FILE, items)
        _bump_rev()
    return tpl


def import_templates_from_text(raw_text: str) -> list[dict[str, Any]]:
    """Import one or more templates from JSON (object/array) or Markdown/plain text."""
    text = str(raw_text or "").strip()
    if not text:
        raise ValueError("导入内容不能为空")

    saved: list[dict[str, Any]] = []
    # 1. Try JSON first
    if text.startswith("{") or text.startswith("["):
        parsed = json.loads(text)
        objs = parsed if isinstance(parsed, list) else [parsed]
        for obj in objs:
            if not isinstance(obj, dict):
                raise ValueError("JSON 模板数组中的每一项必须是对象")
            saved.append(save_custom_template(obj))
        return saved

    # 2. Parse Markdown / plain text sections (# Title / chips / convention)
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    title = re.sub(r"^#+\s*", "", lines[0]).strip()[:80]
    body_lines: list[str] = []
    chips_found: list[str] = []
    conv_lines: list[str] = []
    for ln in lines[1:]:
        low = ln.lower()
        if low.startswith(("芯片:", "芯片：", "chips:", "chips：")):
            val = re.split(r"[:：]", ln, maxsplit=1)[1]
            chips_found.extend([c.strip() for c in re.split(r"[,;，、\s]+", val) if c.strip()])
        elif low.startswith(("约定:", "约定：", "约束:", "约束：", "convention:", "note:")):
            conv_lines.append(re.split(r"[:：]", ln, maxsplit=1)[1].strip())
        else:
            body_lines.append(ln)
    if not chips_found:
        chips_found = sorted(set(re.findall(r"\b(?:74HC\d+[A-Z]*|CD4007|SEG7_CC|SEG7_CA|LED|RES|PULLUP|SW)\b", text, flags=re.IGNORECASE)))
    summary = "\n".join(body_lines).strip() or title
    saved.append(save_custom_template({
        "name": title,
        "chips": chips_found,
        "summary": summary,
        "convention": "；".join(conv_lines),
    }))
    return saved


def delete_custom_template(tpl_id: str) -> bool:
    target = str(tpl_id or "").strip()
    if not target:
        return False
    with _STORE_LOCK:
        items = load_custom_templates()
        new_items = [x for x in items if x.get("id") != target]
        if len(new_items) == len(items):
            return False
        _atomic_write_json(CUSTOM_TEMPLATES_FILE, new_items)
        _bump_rev()
        return True
