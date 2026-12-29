"""Cross-platform runtime configuration, hardware probe, Strata tuning, and manual stable update checker.

100% Python 3.12 standard library (Windows / macOS / Linux).
Decouples:
  1. Model Provider (`managed_strata` | `custom_local` | `cloud` | `workbench_only`)
  2. Agent Harness Profile (`small_model_guarded` | `lightweight` | `workbench_only`)
  3. Managed Strata / Qwen runtime parameters with strict bounds validation & rollback
  4. Manual stable release update check against GitHub Releases (never silent background telemetry)
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import hmac
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

APP_VERSION = "0.2.1"
DEFAULT_UPDATE_REPO = "dlooo21/digital-logic-agent"

PROVIDER_MODES = ("managed_strata", "custom_local", "cloud", "workbench_only")
HARNESS_PROFILES = ("small_model_guarded", "lightweight", "workbench_only")
DESKTOP_CLOSE_ACTIONS = ("ask", "minimize_to_tray", "exit")

STRATA_PRESETS: dict[str, dict[str, Any]] = {
    "verified_8gb_128k": {
        "label": "8GB 显存 + 16GB 内存已验证基线 (128K)",
        "description": "RTX 5060 Laptop 8GB + 16GB DDR5 实测调优参数：~7.2 GiB VRAM，~5-6 GiB 锁页内存，19-34 tok/s。",
        "max_context": 131072,
        "kv_type": "q4_0",
        "kv_resident": 20480,
        "prefill_chunk": 2048,
        "vram_reserve_mib": 700,
        "ple_io": "direct",
        "ram_keep_gib": 5,
        "pcie_tier": 0,
        "presence_penalty": 0.5,
        "reasoning_loop_recovery": "recover",
        "vision_cpu": True,
        "port": 8080,
    },
    "low_memory_32k": {
        "label": "低内存稳健档 (32K)",
        "description": "降低上下文与预填充分块，减少显存与锁页内存压力（仍建议至少 8GB 显存 + 16GB 内存）。",
        "max_context": 32768,
        "kv_type": "q4_0",
        "kv_resident": 8192,
        "prefill_chunk": 512,
        "vram_reserve_mib": 1024,
        "ple_io": "direct",
        "ram_keep_gib": 4,
        "pcie_tier": 0,
        "presence_penalty": 0.5,
        "reasoning_loop_recovery": "recover",
        "vision_cpu": True,
        "port": 8080,
    },
    "high_vram_128k": {
        "label": "高配性能档 (12GB+ 显存 / 32GB+ 内存)",
        "description": "面向 12GB+ 显存与 32GB+ 内存（或 Apple Silicon 32GB+ 统一内存）的大分块高吞吐配置。",
        "max_context": 131072,
        "kv_type": "q4_0",
        "kv_resident": 32768,
        "prefill_chunk": 4096,
        "vram_reserve_mib": 512,
        "ple_io": "direct",
        "ram_keep_gib": 6,
        "pcie_tier": 1,
        "presence_penalty": 0.5,
        "reasoning_loop_recovery": "recover",
        "vision_cpu": True,
        "port": 8080,
    },
}

_CFG_LOCK = threading.RLock()
_MANAGED_PROC_LOCK = threading.RLock()
_MANAGED_STRATA_PROC: subprocess.Popen[Any] | None = None
_UPDATE_LOCK = threading.Lock()
_UPDATE_IN_PROGRESS = False

_TRUSTED_RELEASE_DOWNLOAD_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
_TRUSTED_API_AND_RELEASE_HOSTS = _TRUSTED_RELEASE_DOWNLOAD_HOSTS | frozenset({"api.github.com"})
_WINDOWS_RESERVED_NAMES = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})
_MAX_UPDATE_ARCHIVE_BYTES = 200 * 1024 * 1024
_MAX_UPDATE_EXTRACT_BYTES = 400 * 1024 * 1024
_MAX_UPDATE_EXTRACT_FILES = 8000
_MAX_API_METADATA_BYTES = 2 * 1024 * 1024


def is_desktop_runtime() -> bool:
    return bool(getattr(sys, "frozen", False) or os.environ.get("DLA_DESKTOP_MODE") == "1")


def resolve_app_dir() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resolve_install_dir_raw() -> Path:
    """Return raw (un-resolved) install directory so symlink/junction checks see the real path before resolve()."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).parent


def resolve_install_dir() -> Path:
    return resolve_install_dir_raw().resolve()


def _candidate_install_roots(install_dir: Path | None = None) -> list[Path]:
    root = install_dir or resolve_install_dir()
    roots = [root]
    # On macOS PyInstaller .app bundles, executable lives in Foo.app/Contents/MacOS; also check beside Foo.app
    if (
        platform.system() == "Darwin"
        and root.name == "MacOS"
        and root.parent.name == "Contents"
        and len(root.parents) >= 3
        and root.parents[1].suffix == ".app"
    ):
        roots.append(root.parents[2])
    return roots


def load_desktop_sidecar_config(install_dir: Path | None = None) -> dict[str, Any]:
    """Read optional local-disk-only desktop_config.json next to the executable or macOS .app bundle.

    Security boundary: NEVER writable via HTTP APIs; allows portable/local desktop builds
    to point at an existing user data directory or opt into silent managed Strata launch
    without hardcoding machine-specific paths into source code.
    """
    cfg_path: Path | None = None
    for base in _candidate_install_roots(install_dir):
        cand = base / "desktop_config.json"
        if cand.is_file():
            cfg_path = cand
            break
    if cfg_path is None:
        return {}
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        cfg_dir = cfg_path.parent
        out: dict[str, Any] = {}
        data_dir = str(raw.get("data_dir") or "").strip()
        if data_dir:
            dp = Path(data_dir).expanduser()
            if not dp.is_absolute():
                dp = (cfg_dir / dp).resolve()
            out["data_dir"] = str(dp)
        if isinstance(raw.get("auto_start_strata"), bool):
            out["auto_start_strata"] = raw["auto_start_strata"]
        cmd_path = str(raw.get("managed_strata_cmd") or "").strip()
        if cmd_path:
            cp = Path(cmd_path).expanduser()
            if not cp.is_absolute():
                cp = (cfg_dir / cp).resolve()
            if cp.suffix.lower() in (".cmd", ".bat", ".sh"):
                out["managed_strata_cmd"] = str(cp)
        profile = str(raw.get("managed_strata_profile") or "").strip()
        if profile and re.fullmatch(r"[A-Za-z0-9._-]{1,32}", profile):
            out["managed_strata_profile"] = profile
        return out
    except Exception:
        return {}


def resolve_user_base_dir(app_dir: Path | None = None) -> Path:
    """Resolve persistent writable user data root (OS AppData in desktop mode, repo dir in dev mode)."""
    env_dir = str(os.environ.get("DLA_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    if is_desktop_runtime():
        sys_name = platform.system()
        if sys_name == "Windows":
            base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
            return base / "DigitalLogicAgent"
        if sys_name == "Darwin":
            return Path.home() / "Library" / "Application Support" / "DigitalLogicAgent"
        xdg = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg else (Path.home() / ".local" / "share")
        return base / "DigitalLogicAgent"
    return (app_dir or resolve_app_dir()).resolve()


def settings_file_path(user_base_dir: Path | None = None) -> Path:
    root = user_base_dir or resolve_user_base_dir()
    return root / "data" / "settings.json"


def default_settings() -> dict[str, Any]:
    base_preset = copy.deepcopy(STRATA_PRESETS["verified_8gb_128k"])
    return {
        "schema_version": 1,
        "provider_mode": "managed_strata",
        "harness_profile": "small_model_guarded",
        "llm": {
            "base_url": "http://127.0.0.1:8080",
            "model": "qwen4-35b-a3b-compact",
            "api_key": "",
            "use_system_proxy": False,
            "reasoning_effort_default": "auto",
            "max_tokens": 20480,
            "cloud_cost_round_limit": 24,
        },
        "strata": {
            "preset": "verified_8gb_128k",
            "server_config_path": "",
            "launcher_cmd_path": "",
            "auto_start": False,
            "max_context": base_preset["max_context"],
            "kv_type": base_preset["kv_type"],
            "kv_resident": base_preset["kv_resident"],
            "prefill_chunk": base_preset["prefill_chunk"],
            "vram_reserve_mib": base_preset["vram_reserve_mib"],
            "ple_io": base_preset["ple_io"],
            "ram_keep_gib": base_preset["ram_keep_gib"],
            "pcie_tier": base_preset["pcie_tier"],
            "presence_penalty": base_preset["presence_penalty"],
            "reasoning_loop_recovery": base_preset["reasoning_loop_recovery"],
            "vision_cpu": base_preset["vision_cpu"],
            "port": base_preset["port"],
        },
        "updates": {
            "repo": DEFAULT_UPDATE_REPO,
            "channel": "stable",
            "last_checked_at": "",
        },
        "desktop": {
            "close_action": "ask",
        },
    }


def _clamp_int(val: Any, low: int, high: int, default: int) -> int:
    try:
        if isinstance(val, bool):
            return default
        n = int(val)
        return max(low, min(high, n))
    except Exception:
        return default


def _clamp_float(val: Any, low: float, high: float, default: float) -> float:
    try:
        if isinstance(val, bool):
            return default
        f = float(val)
        return max(low, min(high, round(f, 3)))
    except Exception:
        return default


def normalize_base_url(url: str) -> str:
    raw = str(url or "").strip().rstrip("/")
    if not raw:
        return "http://127.0.0.1:8080"
    if raw.endswith("/v1"):
        raw = raw[:-3].rstrip("/")
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("模型服务地址必须是以 http:// 或 https:// 开头的合法 URL")
    return raw


def is_loopback_url(url: str) -> bool:
    try:
        host = (urlparse(str(url or "")).hostname or "").strip().lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def validate_and_merge_settings(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Strictly validate & merge incoming settings update without accepting arbitrary shell arguments."""
    out = copy.deepcopy(default_settings())
    if isinstance(current, dict):
        for k in ("provider_mode", "harness_profile"):
            if current.get(k) in (PROVIDER_MODES if k == "provider_mode" else HARNESS_PROFILES):
                out[k] = current[k]
        for sec in ("llm", "strata", "updates", "desktop"):
            if isinstance(current.get(sec), dict):
                out[sec].update(current[sec])

    if not isinstance(patch, dict):
        return out

    if "provider_mode" in patch:
        pm = str(patch["provider_mode"] or "").strip()
        if pm not in PROVIDER_MODES:
            raise ValueError(f"不支持的 provider_mode: {pm}")
        out["provider_mode"] = pm

    if "harness_profile" in patch:
        hp = str(patch["harness_profile"] or "").strip()
        if hp not in HARNESS_PROFILES:
            raise ValueError(f"不支持的 harness_profile: {hp}")
        out["harness_profile"] = hp

    prev_netloc = urlparse(str(out["llm"].get("base_url") or "")).netloc.lower()
    if isinstance(patch.get("llm"), dict):
        pl = patch["llm"]
        new_netloc = prev_netloc
        if "base_url" in pl:
            out["llm"]["base_url"] = normalize_base_url(str(pl["base_url"] or ""))
            new_netloc = urlparse(out["llm"]["base_url"]).netloc.lower()
        if "model" in pl:
            out["llm"]["model"] = str(pl["model"] or "").strip()[:120]
        if "api_key" in pl and pl["api_key"] is not None:
            raw_key = str(pl["api_key"]).strip()
            # Keep existing secret ONLY when endpoint host did NOT change (prevents cross-provider key leakage!)
            if raw_key == "__KEEP_EXISTING__":
                if new_netloc != prev_netloc:
                    out["llm"]["api_key"] = ""
            else:
                out["llm"]["api_key"] = raw_key[:256]
        elif new_netloc != prev_netloc:
            out["llm"]["api_key"] = ""
        if "use_system_proxy" in pl:
            out["llm"]["use_system_proxy"] = bool(pl["use_system_proxy"])
        if "reasoning_effort_default" in pl:
            eff = str(pl["reasoning_effort_default"] or "auto").strip().lower()
            if eff in ("auto", "low", "high", "none"):
                out["llm"]["reasoning_effort_default"] = eff
        if "max_tokens" in pl:
            out["llm"]["max_tokens"] = _clamp_int(pl["max_tokens"], 1024, 65536, 20480)
        if "cloud_cost_round_limit" in pl:
            out["llm"]["cloud_cost_round_limit"] = _clamp_int(pl["cloud_cost_round_limit"], 4, 128, 24)

    if isinstance(patch.get("strata"), dict):
        ps = patch["strata"]
        preset_name = str(ps.get("preset") or out["strata"].get("preset") or "verified_8gb_128k").strip()
        if preset_name in STRATA_PRESETS and ps.get("apply_preset") is True:
            pr = STRATA_PRESETS[preset_name]
            out["strata"]["preset"] = preset_name
            for fk in (
                "max_context", "kv_type", "kv_resident", "prefill_chunk",
                "vram_reserve_mib", "ple_io", "ram_keep_gib", "pcie_tier",
                "presence_penalty", "reasoning_loop_recovery", "vision_cpu", "port",
            ):
                out["strata"][fk] = pr[fk]
        elif preset_name in (*STRATA_PRESETS.keys(), "custom"):
            out["strata"]["preset"] = preset_name

        if "server_config_path" in ps:
            out["strata"]["server_config_path"] = str(ps["server_config_path"] or "").strip()[:400]
        if "launcher_cmd_path" in ps:
            out["strata"]["launcher_cmd_path"] = str(ps["launcher_cmd_path"] or "").strip()[:400]
        if "auto_start" in ps:
            out["strata"]["auto_start"] = bool(ps["auto_start"])
        if "max_context" in ps:
            out["strata"]["max_context"] = _clamp_int(ps["max_context"], 8192, 262144, 131072)
        if "kv_type" in ps:
            kv = str(ps["kv_type"] or "q4_0").strip().lower()
            if kv in ("q4_0", "k8v4", "q8_0", "fp16"):
                out["strata"]["kv_type"] = kv
        if "kv_resident" in ps:
            out["strata"]["kv_resident"] = _clamp_int(ps["kv_resident"], 4096, 262144, 20480)
        if "prefill_chunk" in ps:
            out["strata"]["prefill_chunk"] = _clamp_int(ps["prefill_chunk"], 256, 8192, 2048)
        if "vram_reserve_mib" in ps:
            out["strata"]["vram_reserve_mib"] = _clamp_int(ps["vram_reserve_mib"], 256, 4096, 700)
        if "ple_io" in ps:
            pio = str(ps["ple_io"] or "direct").strip().lower()
            if pio in ("direct", "mmap"):
                out["strata"]["ple_io"] = pio
        if "ram_keep_gib" in ps:
            out["strata"]["ram_keep_gib"] = _clamp_int(ps["ram_keep_gib"], 1, 32, 5)
        if "pcie_tier" in ps:
            out["strata"]["pcie_tier"] = _clamp_int(ps["pcie_tier"], 0, 1, 0)
        if "presence_penalty" in ps:
            out["strata"]["presence_penalty"] = _clamp_float(ps["presence_penalty"], 0.0, 2.0, 0.5)
        if "reasoning_loop_recovery" in ps:
            rlr = str(ps["reasoning_loop_recovery"] or "recover").strip().lower()
            if rlr in ("recover", "off", "abort"):
                out["strata"]["reasoning_loop_recovery"] = rlr
        if "vision_cpu" in ps:
            out["strata"]["vision_cpu"] = bool(ps["vision_cpu"])
        if "port" in ps:
            out["strata"]["port"] = _clamp_int(ps["port"], 1024, 65535, 8080)

    if isinstance(patch.get("updates"), dict):
        pu = patch["updates"]
        if "repo" in pu:
            rp = str(pu["repo"] or "").strip()
            if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", rp):
                out["updates"]["repo"] = rp
        if "channel" in pu and str(pu["channel"]) in ("stable",):
            out["updates"]["channel"] = "stable"
        if "last_checked_at" in pu:
            out["updates"]["last_checked_at"] = str(pu["last_checked_at"] or "")[:40]

    if isinstance(patch.get("desktop"), dict):
        pd = patch["desktop"]
        if "close_action" in pd:
            ca = str(pd["close_action"] or "ask").strip().lower()
            if ca in DESKTOP_CLOSE_ACTIONS:
                out["desktop"]["close_action"] = ca

    # Managed local Strata mode ALWAYS enforces local loopback URL, no system proxy, and clears any cloud API key
    if out["provider_mode"] == "managed_strata":
        st_port = int(out["strata"].get("port") or 8080)
        new_local_url = f"http://127.0.0.1:{st_port}"
        if urlparse(out["llm"]["base_url"]).netloc.lower() != urlparse(new_local_url).netloc.lower():
            out["llm"]["api_key"] = ""
        out["llm"]["base_url"] = new_local_url
        out["llm"]["use_system_proxy"] = False

    return out


def load_settings(user_base_dir: Path | None = None) -> dict[str, Any]:
    with _CFG_LOCK:
        fp = settings_file_path(user_base_dir)
        base = default_settings()
        if not fp.is_file():
            return base
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return validate_and_merge_settings(base, raw)
        except Exception:
            pass
        return base


def save_settings(patch: dict[str, Any], user_base_dir: Path | None = None) -> dict[str, Any]:
    with _CFG_LOCK:
        cur = load_settings(user_base_dir)
        merged = validate_and_merge_settings(cur, patch)
        fp = settings_file_path(user_base_dir)
        fp.parent.mkdir(parents=True, exist_ok=True)
        tmp = fp.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, fp)
        return merged


def sanitize_settings_for_ui(cfg: dict[str, Any]) -> dict[str, Any]:
    """Never echo raw API keys back to frontend JS; expose boolean has_api_key + masked hint."""
    out = copy.deepcopy(cfg)
    llm = out.get("llm") if isinstance(out.get("llm"), dict) else {}
    raw_k = str(llm.get("api_key") or "")
    llm["has_api_key"] = bool(raw_k)
    llm["api_key_masked"] = "********" if raw_k else ""
    llm["api_key"] = ""
    out["llm"] = llm
    out["app_version"] = APP_VERSION
    out["presets"] = STRATA_PRESETS
    out["bundled_strata_detected"] = bool(detect_bundled_strata_dir())
    return out


def detect_bundled_strata_dir(install_dir: Path | None = None) -> Path | None:
    """Detect optional bundled Strata runtime folder next to the desktop app (All-in-One Complete Edition)."""
    for root in _candidate_install_roots(install_dir):
        for cand in (root / "strata", root / "runtime" / "strata", root.parent / "strata"):
            if not cand.is_dir():
                continue
            for en in ("strata.exe", "strata"):
                if (cand / en).is_file() or (cand / "bin" / en).is_file():
                    return cand
    return None


def _run_quiet_cmd(cmd: list[str], timeout: float = 3.0) -> str:
    try:
        kwargs: dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "text": True,
            "timeout": timeout,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        res = subprocess.run(cmd, **kwargs)
        if res.returncode == 0:
            return (res.stdout or "").strip()
    except Exception:
        pass
    return ""


def detect_hardware_info(user_base_dir: Path | None = None) -> dict[str, Any]:
    """Cross-platform hardware self-check (CPU, RAM, GPU/VRAM, Disk) for preset recommendation."""
    sys_name = platform.system()
    arch = platform.machine()
    cpu_name = platform.processor() or arch
    ram_gb: float | None = None
    gpu_name = "未检测到独立 NVIDIA GPU"
    vram_gb: float | None = None
    driver_ver = ""
    unified_memory = False

    if sys_name == "Windows":
        ram_out = _run_quiet_cmd(
            ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory"],
            timeout=4.0,
        )
        if ram_out.isdigit():
            ram_gb = round(int(ram_out) / (1024**3), 1)
        cpu_out = _run_quiet_cmd(
            ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor | Select-Object -First 1).Name"],
            timeout=4.0,
        )
        if cpu_out:
            cpu_name = cpu_out
    elif sys_name == "Darwin":
        brand = _run_quiet_cmd(["sysctl", "-n", "machdep.cpu.brand_string"])
        if brand:
            cpu_name = brand
        mem_s = _run_quiet_cmd(["sysctl", "-n", "hw.memsize"])
        if mem_s.isdigit():
            ram_gb = round(int(mem_s) / (1024**3), 1)
        if arch.lower() in ("arm64", "aarch64"):
            unified_memory = True
            gpu_name = f"Apple Silicon Metal 统一内存 ({cpu_name})"
            vram_gb = ram_gb
    else:
        try:
            with open("/proc/meminfo", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        kb = int(line.split()[1])
                        ram_gb = round(kb / (1024**2), 1)
                        break
        except Exception:
            pass

    if not unified_memory:
        nv = _run_quiet_cmd(
            ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
            timeout=3.0,
        )
        if nv:
            first_line = nv.splitlines()[0]
            parts = [p.strip() for p in first_line.split(",")]
            if len(parts) >= 2:
                gpu_name = parts[0]
                try:
                    vram_gb = round(float(parts[1]) / 1024.0, 1)
                except Exception:
                    vram_gb = None
                if len(parts) >= 3:
                    driver_ver = parts[2]

    disk_root = user_base_dir or resolve_user_base_dir()
    disk_free_gb: float | None = None
    try:
        disk_root.mkdir(parents=True, exist_ok=True)
        du = shutil.disk_usage(disk_root)
        disk_free_gb = round(du.free / (1024**3), 1)
    except Exception:
        pass

    meets_baseline = False
    recommended = "low_memory_32k"
    advisory = "当前设备低于实测基线（8GB 独显 + 16GB 内存，或 Apple Silicon 24GB+ 统一内存），本地 35B 模型体验可能较差或无法加载；建议使用纯工作台模式或接入外部大模型。"

    if unified_memory and ram_gb is not None:
        if ram_gb >= 32:
            meets_baseline = True
            recommended = "high_vram_128k"
            advisory = "检测到 32GB+ Apple Silicon 统一内存，可流畅尝试 128K 高配档（需使用 macOS Metal 版 Strata）。"
        elif ram_gb >= 24:
            meets_baseline = True
            recommended = "verified_8gb_128k"
            advisory = "检测到 24GB Apple Silicon 统一内存，建议从 128K 标准档起步并关闭高内存后台应用。"
        elif ram_gb >= 16:
            recommended = "low_memory_32k"
            advisory = "16GB Apple Silicon 统一内存运行 35B Compact 较为吃紧，建议优先用低内存 32K 档或独立 Harness 接轻量本地模型。"
    elif vram_gb is not None and ram_gb is not None:
        if vram_gb >= 11.5 and ram_gb >= 30:
            meets_baseline = True
            recommended = "high_vram_128k"
            advisory = "显卡与内存高于 8GB+16GB 基线，可尝试 128K 高配性能档。"
        elif vram_gb >= 7.5 and ram_gb >= 15.0:
            meets_baseline = True
            recommended = "verified_8gb_128k"
            advisory = "符合 8GB 显存 + 16GB 内存实测基线；建议使用已验证 128K 参数，运行前关闭高显存壁纸/多余网页标签。"

    return {
        "ok": True,
        "os": f"{sys_name} {platform.release()} ({arch})",
        "cpu": cpu_name,
        "ram_gb": ram_gb,
        "gpu": gpu_name,
        "vram_gb": vram_gb,
        "driver_version": driver_ver,
        "unified_memory": unified_memory,
        "disk_free_gb": disk_free_gb,
        "meets_baseline": meets_baseline,
        "recommended_preset": recommended,
        "advisory": advisory,
    }


def _parse_semver(tag: str) -> tuple[int, int, int]:
    cleaned = str(tag or "").strip().lstrip("vV")
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", cleaned)
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def check_stable_update(
    *,
    current_version: str = APP_VERSION,
    repo: str = DEFAULT_UPDATE_REPO,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Manually query GitHub Releases for the latest published stable version (never runs automatically)."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", str(repo or "")):
        return {"ok": False, "error": "更新仓库名格式不合法"}

    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"DigitalLogicAgent/{current_version}",
        },
        method="GET",
    )
    checked_at = dt.datetime.now().isoformat(timespec="seconds")
    try:
        opener = _safe_https_opener()
        with opener.open(req, timeout=timeout) as resp:
            if not _validate_final_download_url(resp.geturl(), allow_api=True):
                return {
                    "ok": False,
                    "current_version": current_version,
                    "checked_at": checked_at,
                    "repo": repo,
                    "error": "更新检查被重定向至非受信任域名，已中止。",
                }
            raw_meta = resp.read(_MAX_API_METADATA_BYTES + 1)
            if len(raw_meta) > _MAX_API_METADATA_BYTES:
                return {
                    "ok": False,
                    "current_version": current_version,
                    "checked_at": checked_at,
                    "repo": repo,
                    "error": "Release 元数据体积超过安全上限。",
                }
            data = json.loads(raw_meta.decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {
                "ok": True,
                "current_version": current_version,
                "latest_version": current_version,
                "has_update": False,
                "checked_at": checked_at,
                "repo": repo,
                "status": "no_release_yet",
                "message": "当前仓库暂未发布公开稳定版 Release（或仓库处于私有状态）。",
            }
        return {
            "ok": False,
            "current_version": current_version,
            "checked_at": checked_at,
            "repo": repo,
            "error": f"检查更新失败（HTTP {exc.code}），请检查网络或代理设置。",
        }
    except Exception as exc:
        return {
            "ok": False,
            "current_version": current_version,
            "checked_at": checked_at,
            "repo": repo,
            "error": f"无法连接 GitHub Releases：{exc}",
        }

    tag = str(data.get("tag_name") or "").strip()
    is_pre = bool(data.get("prerelease") or data.get("draft"))
    cur_v = _parse_semver(current_version)
    lat_v = _parse_semver(tag)
    has_update = bool((not is_pre) and lat_v > cur_v)

    sys_name = platform.system().lower()
    assets_out: list[dict[str, Any]] = []
    recommended_asset: dict[str, Any] | None = None
    self_update_asset: dict[str, Any] | None = None
    for a in (data.get("assets") or []):
        if not isinstance(a, dict):
            continue
        aname = str(a.get("name") or "")
        item = {
            "name": aname,
            "size_mb": round(int(a.get("size") or 0) / (1024 * 1024), 2),
            "download_url": str(a.get("browser_download_url") or ""),
            "digest": str(a.get("digest") or ""),
        }
        assets_out.append(item)
        al = aname.lower()
        if sys_name == "windows" and (al.endswith(".exe") or ("win" in al and al.endswith(".zip"))):
            recommended_asset = recommended_asset or item
            if "win" in al and al.endswith(".zip"):
                self_update_asset = self_update_asset or item
        elif sys_name == "darwin" and (al.endswith(".dmg") or ("mac" in al and al.endswith(".zip"))):
            recommended_asset = recommended_asset or item
            if al.endswith(".dmg"):
                self_update_asset = self_update_asset or item

    self_upd = _can_self_update()
    can_auto = bool(
        self_upd["supported"]
        and has_update
        and repo == DEFAULT_UPDATE_REPO
        and self_update_asset is not None
    )
    return {
        "ok": True,
        "current_version": current_version,
        "latest_version": tag.lstrip("vV") or current_version,
        "tag_name": tag,
        "has_update": has_update,
        "can_self_update": can_auto,
        "self_update_mode": self_upd["mode"] if can_auto else "none",
        "self_update_asset": self_update_asset,
        "checked_at": checked_at,
        "repo": repo,
        "release_name": str(data.get("name") or tag),
        "release_url": str(data.get("html_url") or f"https://github.com/{repo}/releases"),
        "published_at": str(data.get("published_at") or ""),
        "notes": str(data.get("body") or "")[:2000],
        "recommended_asset": recommended_asset,
        "assets": assets_out,
        "status": "update_available" if has_update else "up_to_date",
        "message": (
            f"发现新稳定版本 {tag}（当前 v{current_version}）"
            if has_update
            else f"当前已是最新稳定版（v{current_version}）"
        ),
    }


class _TrustedGitHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Enforce per-hop HTTPS + trusted GitHub hostname allowlist BEFORE following any redirect."""

    def __init__(self, *, allow_api: bool = False) -> None:
        super().__init__()
        self._allow_api = allow_api

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _validate_final_download_url(newurl, allow_api=self._allow_api):
            raise urllib.error.URLError(f"Blocked untrusted redirect target: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _safe_https_opener(*, allow_api: bool = True) -> urllib.request.OpenerDirector:
    import ssl

    for env_k in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        v = os.environ.get(env_k)
        if v and not os.path.exists(v):
            os.environ.pop(env_k, None)
    ssl_ctx = ssl.create_default_context()
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl_ctx),
        _TrustedGitHubRedirectHandler(allow_api=allow_api),
    )


def _can_self_update(*, _frozen_override: bool | None = None) -> dict[str, Any]:
    is_frozen = _frozen_override if _frozen_override is not None else bool(getattr(sys, "frozen", False))
    sys_name = platform.system()
    if not is_frozen:
        return {"supported": False, "mode": "none"}
    if sys_name == "Windows":
        return {"supported": True, "mode": "windows_inplace"}
    if sys_name == "Darwin":
        return {"supported": True, "mode": "macos_dmg"}
    return {"supported": False, "mode": "none"}


def _validate_trusted_release_url(url: str, repo: str = DEFAULT_UPDATE_REPO) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
        if parsed.scheme != "https":
            return False
        if (parsed.hostname or "").lower() != "github.com":
            return False
        if parsed.port not in (None, 443):
            return False
        expected_prefix = f"/{repo}/releases/download/"
        return parsed.path.startswith(expected_prefix) and ".." not in parsed.path
    except Exception:
        return False


def _validate_final_download_url(url: str, *, allow_api: bool = False) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
        if parsed.scheme != "https":
            return False
        if parsed.port not in (None, 443):
            return False
        allowed = _TRUSTED_API_AND_RELEASE_HOSTS if allow_api else _TRUSTED_RELEASE_DOWNLOAD_HOSTS
        return (parsed.hostname or "").lower() in allowed
    except Exception:
        return False


def _parse_sha256sums(text: str, filename: str) -> tuple[str, str]:
    """Parse SHA256SUMS.txt strictly; rejects duplicate/ambiguous matches."""
    want = Path(str(filename or "")).name
    if not want:
        return "", "目标文件名为空"
    matches: list[str] = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line)
        if not m:
            continue
        cand_name = m.group(2).strip().lstrip("./")
        if Path(cand_name).name == want:
            matches.append(m.group(1).lower())
    if not matches:
        return "", f"SHA256SUMS.txt 中缺少 {want} 的校验记录"
    if len(set(matches)) > 1 or len(matches) > 1:
        return "", f"SHA256SUMS.txt 中存在重复的 {want} 条目，已拒绝更新"
    return matches[0], ""


def _extract_asset_sha256(
    asset: dict[str, Any],
    all_assets: list[dict[str, Any]],
    *,
    repo: str = DEFAULT_UPDATE_REPO,
    timeout: float = 20.0,
) -> tuple[str, str]:
    """Strict non-downgrading SHA-256 verification: every present source MUST be valid and consistent."""
    digest_hex = ""
    raw_dig = str(asset.get("digest") or "").strip()
    if raw_dig:
        m_dig = re.fullmatch(r"sha256:([0-9a-fA-F]{64})", raw_dig)
        if not m_dig:
            return "", "GitHub Release digest 字段格式异常，已拒绝降级更新"
        digest_hex = m_dig.group(1).lower()

    sums_hex = ""
    sums_asset = next(
        (a for a in all_assets if isinstance(a, dict) and str(a.get("name") or "") == "SHA256SUMS.txt"),
        None,
    )
    if sums_asset is not None:
        sums_url = str(sums_asset.get("download_url") or "")
        if not _validate_trusted_release_url(sums_url, repo):
            return "", "SHA256SUMS.txt 下载地址未通过可信源校验"
        try:
            req = urllib.request.Request(
                sums_url,
                headers={"User-Agent": f"DigitalLogicAgent/{APP_VERSION}"},
                method="GET",
            )
            opener = _safe_https_opener(allow_api=False)
            with opener.open(req, timeout=timeout) as resp:
                if not _validate_final_download_url(resp.geturl(), allow_api=False):
                    return "", "SHA256SUMS.txt 重定向目标不在可信域名白名单内"
                raw_bytes = resp.read(256 * 1024 + 1)
                if len(raw_bytes) > 256 * 1024:
                    return "", "SHA256SUMS.txt 文件体积异常"
                sums_hex, parse_err = _parse_sha256sums(
                    raw_bytes.decode("utf-8", errors="replace"),
                    str(asset.get("name") or ""),
                )
                if parse_err:
                    return "", parse_err
        except Exception as exc:
            return "", f"下载 SHA256SUMS.txt 失败：{exc}"

    if digest_hex and sums_hex and not hmac.compare_digest(digest_hex, sums_hex):
        return "", "安全校验失败：SHA256SUMS.txt 与 GitHub Release 摘要不一致"
    chosen = sums_hex or digest_hex
    if not chosen:
        return "", "该版本缺少可验证的 SHA-256 校验值，已拒绝自动更新"
    return chosen, ""


def _download_verified_file(
    url: str,
    dest: Path,
    expected_sha256: str,
    *,
    repo: str = DEFAULT_UPDATE_REPO,
    max_bytes: int = _MAX_UPDATE_ARCHIVE_BYTES,
    timeout: float = 120.0,
    total_budget_s: float = 300.0,
) -> tuple[bool, str]:
    if not _validate_trusted_release_url(url, repo):
        return False, "下载地址不在受信任的官方 Release 域名与仓库路径内"
    if not re.fullmatch(r"[0-9a-f]{64}", str(expected_sha256 or "").lower()):
        return False, "期望 SHA-256 格式无效"
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"DigitalLogicAgent/{APP_VERSION}"},
        method="GET",
    )
    hasher = hashlib.sha256()
    total = 0
    deadline = time.monotonic() + max(15.0, float(total_budget_s))
    try:
        opener = _safe_https_opener(allow_api=False)
        with opener.open(req, timeout=timeout) as resp:
            if not _validate_final_download_url(resp.geturl(), allow_api=False):
                return False, "下载重定向目标不在可信 GitHub 域名白名单内"
            with open(dest, "wb") as out_f:
                while True:
                    if time.monotonic() > deadline:
                        raise TimeoutError("更新包总下载时间超过安全上限")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("下载包体积超过安全上限")
                    hasher.update(chunk)
                    out_f.write(chunk)
    except Exception as exc:
        try:
            if dest.exists():
                dest.unlink()
        except OSError:
            pass
        return False, f"下载更新包失败：{exc}"

    actual = hasher.hexdigest().lower()
    if not hmac.compare_digest(actual, expected_sha256.lower()):
        try:
            if dest.exists():
                dest.unlink()
        except OSError:
            pass
        return False, "更新包 SHA-256 校验不通过，已删除损坏文件并中止更新"
    return True, ""


def _safe_extract_windows_zip(zip_path: Path, extract_dir: Path) -> tuple[bool, str]:
    """Safely extract Windows desktop zip with Zip-Slip, symlink, Windows-name, collision & actual-byte guards."""
    extract_root = extract_dir.resolve()
    extract_root.mkdir(parents=True, exist_ok=True)
    skip_names = {"desktop_config.json", "settings.json", ".strata_lease.json"}
    seen_files_ci: set[str] = set()
    seen_dirs_ci: set[str] = set()
    total_written = 0
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_UPDATE_EXTRACT_FILES:
                return False, "更新包文件数量超过安全上限"
            for info in infos:
                raw_name = info.filename.replace("\\", "/")
                if not raw_name or raw_name.startswith("/") or ":" in raw_name:
                    return False, f"更新包含非法路径：{info.filename}"
                parts = [p for p in raw_name.split("/") if p not in ("", ".")]
                if not parts:
                    continue
                for seg in parts:
                    if seg == ".." or seg.endswith(" ") or seg.endswith("."):
                        return False, f"更新包含非法 Windows 路径段：{info.filename}"
                    stem = seg.split(".", 1)[0].lower()
                    if stem in _WINDOWS_RESERVED_NAMES:
                        return False, f"更新包含 Windows 保留设备名：{info.filename}"
                mode = (info.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(mode):
                    return False, f"更新包不允许包含符号链接：{info.filename}"
                rel_ci = "/".join(p.lower() for p in parts)
                if info.is_dir():
                    if rel_ci in seen_files_ci:
                        return False, f"更新包存在文件与目录路径冲突：{info.filename}"
                    seen_dirs_ci.add(rel_ci)
                    continue
                if parts[-1].lower() in skip_names:
                    continue
                if rel_ci in seen_files_ci or rel_ci in seen_dirs_ci:
                    return False, f"更新包存在重复或大小写冲突路径：{info.filename}"
                for k in range(1, len(parts)):
                    anc_ci = "/".join(p.lower() for p in parts[:k])
                    if anc_ci in seen_files_ci:
                        return False, f"更新包存在文件与父目录冲突：{info.filename}"
                    seen_dirs_ci.add(anc_ci)
                seen_files_ci.add(rel_ci)
                target = (extract_root / Path(*parts)).resolve()
                if not target.is_relative_to(extract_root):
                    return False, f"更新包路径越界：{info.filename}"
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_f, open(target, "wb") as dst_f:
                    while True:
                        buf = src_f.read(65536)
                        if not buf:
                            break
                        total_written += len(buf)
                        if total_written > _MAX_UPDATE_EXTRACT_BYTES:
                            return False, "更新包实际解压体积超过安全上限"
                        dst_f.write(buf)
    except zipfile.BadZipFile:
        return False, "更新包不是有效的 ZIP 压缩文件"
    except Exception as exc:
        return False, f"解压更新包失败：{exc}"

    exe_ok = (extract_root / "DigitalLogicAgent.exe").is_file() and (extract_root / "DigitalLogicAgent.exe").stat().st_size > 0
    internal_ok = (extract_root / "_internal").is_dir()
    if not (exe_ok and internal_ok):
        return False, "更新包结构不完整（缺少 DigitalLogicAgent.exe 或 _internal 目录）"
    return True, ""


def _install_dir_mutex_name(install_dir: Path) -> str:
    norm = str(install_dir.resolve()).lower()
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]
    return f"Local\\DigitalLogicAgentUpdate_{digest}"


_WINDOWS_UPDATER_PS1 = "\r\n".join([
    "param(",
    "    [Parameter(Mandatory=$true)][int]$TargetPid,",
    "    [Parameter(Mandatory=$true)][string]$InstallDir,",
    "    [Parameter(Mandatory=$true)][string]$PayloadDir,",
    "    [Parameter(Mandatory=$true)][string]$StagingRoot,",
    "    [Parameter(Mandatory=$true)][string]$ErrorLogPath,",
    "    [Parameter(Mandatory=$true)][string]$MutexName,",
    "    [Parameter(Mandatory=$true)][string]$ExpectedVersion,",
    "    [string]$ExeName = 'DigitalLogicAgent.exe',",
    "    [int]$ExitWaitSeconds = 90,",
    "    [int]$HealthWaitSeconds = 25",
    ")",
    "$ErrorActionPreference = 'Stop'",
    "$doneFlag = Join-Path $StagingRoot 'helper_done.flag'",
    "$readyFile = Join-Path $StagingRoot 'new_version_ready.flag'",
    "$mutex = $null",
    "$hasMutex = $false",
    "function Write-ErrLog([string]$Msg) {",
    "    try { Set-Content -LiteralPath $ErrorLogPath -Value $Msg -Encoding utf8 } catch {}",
    "}",
    "function Mark-Done([string]$Status) {",
    "    try { Set-Content -LiteralPath $doneFlag -Value $Status -Encoding ascii } catch {}",
    "}",
    "try {",
    "    $mutex = New-Object System.Threading.Mutex($false, $MutexName)",
    "    try {",
    "        $hasMutex = $mutex.WaitOne(15000)",
    "    } catch [System.Threading.AbandonedMutexException] {",
    "        $hasMutex = $true",
    "    }",
    "    if (-not $hasMutex) {",
    "        Write-ErrLog 'Update aborted: another update helper holds the install-directory mutex.'",
    "        Mark-Done 'busy'",
    "        exit 1",
    "    }",
    "    $deadline = (Get-Date).AddSeconds([Math]::Max(5, $ExitWaitSeconds))",
    "    while ((Get-Date) -lt $deadline) {",
    "        if (-not (Get-Process -Id $TargetPid -ErrorAction SilentlyContinue)) { break }",
    "        Start-Sleep -Milliseconds 300",
    "    }",
    "    if (Get-Process -Id $TargetPid -ErrorAction SilentlyContinue) {",
    "        Write-ErrLog ('Update aborted: previous process did not exit within ' + $ExitWaitSeconds + 's.')",
    "        Mark-Done 'timeout_exit'",
    "        exit 1",
    "    }",
    "    Start-Sleep -Milliseconds 400",
    "    $targetExeFull = [System.IO.Path]::GetFullPath((Join-Path $InstallDir $ExeName))",
    "    try {",
    "        $otherProcs = Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object { $_.ExecutablePath -and ([System.IO.Path]::GetFullPath($_.ExecutablePath).Equals($targetExeFull, [System.StringComparison]::OrdinalIgnoreCase)) }",
    "    } catch {",
    "        Write-ErrLog ('Update aborted: failed to enumerate running processes safely: ' + $_.Exception.Message)",
    "        Mark-Done 'proc_enum_failed'",
    "        exit 1",
    "    }",
    "    if ($otherProcs) {",
    "        Write-ErrLog 'Update aborted: another instance from the same install directory is still running.'",
    "        Mark-Done 'other_instance_running'",
    "        exit 1",
    "    }",
    "    $backupDir = Join-Path $StagingRoot 'backup_prev'",
    "    New-Item -ItemType Directory -Path $backupDir -Force | Out-Null",
    "    $movedOld = New-Object System.Collections.Generic.List[string]",
    "    $movedNew = New-Object System.Collections.Generic.List[string]",
    "    function Move-WithRetry([string]$Src, [string]$Dst) {",
    "        for ($i = 0; $i -lt 25; $i++) {",
    "            try {",
    "                Move-Item -LiteralPath $Src -Destination $Dst -Force",
    "                return",
    "            } catch {",
    "                if ($i -eq 24) { throw }",
    "                Start-Sleep -Milliseconds 400",
    "            }",
    "        }",
    "    }",
    "    $newProc = $null",
    "    try {",
    "        foreach ($name in @($ExeName, '_internal')) {",
    "            $oldPath = Join-Path $InstallDir $name",
    "            if (Test-Path -LiteralPath $oldPath) {",
    "                Move-WithRetry $oldPath (Join-Path $backupDir $name)",
    "                $movedOld.Add($name)",
    "            }",
    "        }",
    "        foreach ($name in @($ExeName, '_internal')) {",
    "            $newPath = Join-Path $PayloadDir $name",
    "            Move-WithRetry $newPath (Join-Path $InstallDir $name)",
    "            $movedNew.Add($name)",
    "        }",
    "        if (Test-Path -LiteralPath $readyFile) { Remove-Item -LiteralPath $readyFile -Force }",
    "        $env:PYINSTALLER_RESET_ENVIRONMENT = '1'",
    "        $env:DLA_UPDATE_READY_FILE = $readyFile",
    "        $newProc = Start-Process -FilePath $targetExeFull -WorkingDirectory $InstallDir -PassThru",
    "        $healthDeadline = (Get-Date).AddSeconds([Math]::Max(3, $HealthWaitSeconds))",
    "        $healthy = $false",
    "        while ((Get-Date) -lt $healthDeadline) {",
    "            $newProc.Refresh()",
    "            if ($newProc.HasExited) { break }",
    "            if (Test-Path -LiteralPath $readyFile) {",
    "                $gotVer = (Get-Content -LiteralPath $readyFile -Raw -ErrorAction SilentlyContinue)",
    "                if ($gotVer -and $gotVer.Trim() -eq $ExpectedVersion) {",
    "                    Start-Sleep -Seconds 1",
    "                    $newProc.Refresh()",
    "                    if (-not $newProc.HasExited) { $healthy = $true }",
    "                    break",
    "                }",
    "            }",
    "            Start-Sleep -Milliseconds 250",
    "        }",
    "        if (-not $healthy) {",
    "            if ($newProc -and -not $newProc.HasExited) {",
    "                try { $newProc.Kill(); $newProc.WaitForExit(5000) | Out-Null } catch {}",
    "            }",
    "            throw ('New version failed startup health check (expected live process + ready marker ' + $ExpectedVersion + ').')",
    "        }",
    "    } catch {",
    "        $errMsg = $_.Exception.Message",
    "        $rollbackFailures = New-Object System.Collections.Generic.List[string]",
    "        $failedRemove = New-Object System.Collections.Generic.HashSet[string]([System.StringComparer]::OrdinalIgnoreCase)",
    "        foreach ($name in $movedNew) {",
    "            $cur = Join-Path $InstallDir $name",
    "            if (Test-Path -LiteralPath $cur) {",
    "                try { Remove-Item -LiteralPath $cur -Recurse -Force } catch { $rollbackFailures.Add('remove ' + $name + ': ' + $_.Exception.Message); [void]$failedRemove.Add($name) }",
    "            }",
    "        }",
    "        foreach ($name in $movedOld) {",
    "            if ($failedRemove.Contains($name)) { continue }",
    "            $bak = Join-Path $backupDir $name",
    "            $dst = Join-Path $InstallDir $name",
    "            if (-not (Test-Path -LiteralPath $bak)) {",
    "                $rollbackFailures.Add('backup missing for ' + $name)",
    "                continue",
    "            }",
    "            if (Test-Path -LiteralPath $dst) {",
    "                $rollbackFailures.Add('destination still occupied before restore: ' + $name)",
    "                continue",
    "            }",
    "            try { Move-WithRetry $bak $dst } catch { $rollbackFailures.Add('restore ' + $name + ': ' + $_.Exception.Message) }",
    "            if (-not (Test-Path -LiteralPath $dst)) { $rollbackFailures.Add('missing after restore: ' + $name) }",
    "        }",
    "        if ($rollbackFailures.Count -gt 0) {",
    "            Write-ErrLog ('Update failed (' + $errMsg + '); ROLLBACK INCOMPLETE (backup kept at ' + $backupDir + '): ' + ($rollbackFailures -join '; '))",
    "            Mark-Done 'rollback_incomplete'",
    "            exit 2",
    "        }",
    "        Write-ErrLog ('Update failed and verified rollback succeeded: ' + $errMsg)",
    "        Mark-Done 'rolled_back'",
    "        Remove-Item Env:DLA_UPDATE_READY_FILE -ErrorAction SilentlyContinue",
    "        if (Test-Path -LiteralPath $targetExeFull) { Start-Process -FilePath $targetExeFull -WorkingDirectory $InstallDir }",
    "        exit 1",
    "    }",
    "    Mark-Done 'ok'",
    "    Remove-Item -LiteralPath $StagingRoot -Recurse -Force -ErrorAction SilentlyContinue",
    "} finally {",
    "    if ($hasMutex -and $mutex) { try { $mutex.ReleaseMutex() } catch {} }",
    "    if ($mutex) { try { $mutex.Dispose() } catch {} }",
    "}",
    "",
])


def _find_windows_powershell() -> str:
    sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
    win_ps = Path(sys_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if win_ps.is_file():
        return str(win_ps)
    found = shutil.which("pwsh") or shutil.which("powershell")
    return found or "powershell.exe"


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junc = getattr(path, "is_junction", None)
        if callable(is_junc) and is_junc():
            return True
    except OSError:
        return True
    return False


def apply_stable_update(
    *,
    current_version: str = APP_VERSION,
    expected_tag: str = "",
    user_base_dir: Path | None = None,
    install_dir: Path | None = None,
    exit_callback=None,
    on_unlock=None,
    _frozen_override: bool | None = None,
) -> dict[str, Any]:
    """Download, strictly SHA-256 verify, and apply the latest stable Release from DEFAULT_UPDATE_REPO.

    Security & recovery invariants:
      - Always pinned to DEFAULT_UPDATE_REPO (never accepts custom URLs or tampered settings.updates.repo).
      - Only runs in frozen standalone desktop builds (never overwrites source checkouts).
      - Fails closed on untrusted redirects, missing/ambiguous/mismatched SHA-256, Zip-Slip, or symlinks.
      - On Windows: stages on the SAME volume as install_dir, guards with an install-dir named mutex,
        verifies new-version startup health before removing backup, preserves desktop_config.json and
        user data, and tracks movedOld/movedNew separately for non-destructive rollback.
    """
    global _UPDATE_IN_PROGRESS
    self_upd = _can_self_update(_frozen_override=_frozen_override)
    if not self_upd["supported"]:
        return {"ok": False, "code": "UNSUPPORTED_ENV", "error": "当前为源码或非受支持环境，仅打包后的独立桌面客户端支持一键更新"}

    with _UPDATE_LOCK:
        if _UPDATE_IN_PROGRESS:
            return {"ok": False, "code": "UPDATE_IN_PROGRESS", "error": "已有更新任务正在进行中，请稍候"}
        _UPDATE_IN_PROGRESS = True

    staging_root: Path | None = None
    keep_staging_for_helper = False
    try:
        # Always query hardcoded DEFAULT_UPDATE_REPO (prevent settings tampering hijack!)
        info = check_stable_update(current_version=current_version, repo=DEFAULT_UPDATE_REPO, timeout=12.0)
        if not info.get("ok"):
            return {"ok": False, "code": "CHECK_FAILED", "error": str(info.get("error") or "检查更新失败")}
        if not info.get("has_update"):
            return {"ok": False, "code": "UP_TO_DATE", "error": str(info.get("message") or "当前已是最新稳定版")}
        if not str(expected_tag or "").strip():
            return {"ok": False, "code": "MISSING_EXPECTED_TAG", "error": "缺少用户确认的目标版本号 expected_tag，请先检查更新后重试"}
        if str(info.get("tag_name") or "").strip() != str(expected_tag).strip():
            return {
                "ok": False,
                "code": "VERSION_CHANGED",
                "error": f"远端最新版本已变更为 {info.get('tag_name')}（与确认版本 {expected_tag} 不一致），请重新检查更新后确认",
            }
        asset = info.get("self_update_asset")
        if not isinstance(asset, dict) or not asset.get("download_url"):
            return {"ok": False, "code": "NO_SELF_UPDATE_ASSET", "error": "最新版本暂未提供支持一键更新的安装包"}

        expected_sha256, sha_err = _extract_asset_sha256(
            asset,
            list(info.get("assets") or []),
            repo=DEFAULT_UPDATE_REPO,
        )
        if sha_err or not expected_sha256:
            return {"ok": False, "code": "SHA256_FAILED", "error": sha_err or "无法获取有效 SHA-256 校验值"}

        ubd = (user_base_dir or resolve_user_base_dir()).resolve()
        asset_name = Path(str(asset["name"])).name

        if self_upd["mode"] == "windows_inplace":
            raw_install = install_dir if install_dir is not None else resolve_install_dir_raw()
            if (
                _is_reparse_or_symlink(raw_install)
                or _is_reparse_or_symlink(raw_install / "_internal")
                or _is_reparse_or_symlink(raw_install / "DigitalLogicAgent.exe")
            ):
                return {"ok": False, "code": "UNSAFE_INSTALL_DIR", "error": "安装目录或其运行库包含符号链接/联接点，已拒绝自动覆盖"}
            target_install = raw_install.resolve()
            if not (target_install / "DigitalLogicAgent.exe").is_file():
                return {"ok": False, "code": "INSTALL_DIR_NOT_FOUND", "error": "无法定位当前桌面安装目录，请改用手动下载更新"}
            # Ensure user data dir is NOT inside _internal (which gets replaced!)
            try:
                if ubd.is_relative_to(target_install / "_internal"):
                    return {"ok": False, "code": "UNSAFE_DATA_LAYOUT", "error": "用户数据目录位于 _internal 内部，已拒绝自动更新以防数据丢失"}
            except Exception:
                pass
            if not asset_name.lower().endswith(".zip"):
                return {"ok": False, "code": "UNSUPPORTED_ASSET", "error": f"当前自动更新仅支持 Windows ZIP 发行包（收到 {asset_name}）"}

            # Stage on the SAME volume inside target_install so Move-Item is atomic & never fails cross-drive (P0-01!)
            staging_root = target_install / f".dla_update_staging_{uuid.uuid4().hex[:8]}"
            try:
                staging_root.mkdir(parents=True, exist_ok=False)
            except OSError:
                staging_root = None
                return {"ok": False, "code": "INSTALL_DIR_READONLY", "error": "当前安装目录无写入权限（例如 Program Files），请手动下载覆盖或移至用户目录"}

            archive_path = staging_root / asset_name
            ok_dl, dl_err = _download_verified_file(
                str(asset["download_url"]),
                archive_path,
                expected_sha256,
                repo=DEFAULT_UPDATE_REPO,
            )
            if not ok_dl:
                return {"ok": False, "code": "DOWNLOAD_FAILED", "error": dl_err}

            payload_dir = staging_root / "payload"
            ok_ex, ex_err = _safe_extract_windows_zip(archive_path, payload_dir)
            if not ok_ex:
                return {"ok": False, "code": "EXTRACT_FAILED", "error": ex_err}

            ps1_path = staging_root / "apply_update.ps1"
            ps1_path.write_bytes(_WINDOWS_UPDATER_PS1.encode("ascii"))
            err_log_path = ubd / "update_error.log"
            err_log_path.parent.mkdir(parents=True, exist_ok=True)
            mutex_name = _install_dir_mutex_name(target_install)
            ps_exe = _find_windows_powershell()
            cmd = [
                ps_exe,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(ps1_path),
                "-TargetPid",
                str(os.getpid()),
                "-InstallDir",
                str(target_install),
                "-PayloadDir",
                str(payload_dir),
                "-StagingRoot",
                str(staging_root),
                "-ErrorLogPath",
                str(err_log_path),
                "-MutexName",
                mutex_name,
                "-ExpectedVersion",
                str(info["latest_version"]),
                "-ExeName",
                "DigitalLogicAgent.exe",
            ]
            creationflags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            )
            helper_proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
                close_fds=True,
            )
            keep_staging_for_helper = True

            # P0-04: Wait indefinitely for helper process termination so _UPDATE_IN_PROGRESS NEVER locks permanently!
            st_ref = staging_root

            def _watch_helper_exit() -> None:
                try:
                    helper_proc.wait()
                except Exception:
                    pass
                try:
                    if st_ref.exists() and not (st_ref / "backup_prev").exists():
                        shutil.rmtree(st_ref, ignore_errors=True)
                except Exception:
                    pass
                with _UPDATE_LOCK:
                    global _UPDATE_IN_PROGRESS
                    _UPDATE_IN_PROGRESS = False
                if callable(on_unlock):
                    try:
                        on_unlock()
                    except Exception:
                        pass

            threading.Thread(target=_watch_helper_exit, name="dla-update-helper-watch", daemon=True).start()
            if callable(exit_callback):
                threading.Timer(0.15, exit_callback).start()
            return {
                "ok": True,
                "mode": "windows_inplace",
                "restarting": True,
                "target_version": info["latest_version"],
                "sha256": expected_sha256,
                "message": f"已完成 v{info['latest_version']} 下载与 SHA-256 校验，正在退出并自动替换重启（不会影响你的历史记录与本地模型配置）...",
            }

        if self_upd["mode"] == "macos_dmg":
            if not asset_name.lower().endswith(".dmg"):
                return {"ok": False, "code": "UNSUPPORTED_ASSET", "error": f"当前 macOS 引导更新仅支持 DMG 镜像（收到 {asset_name}）"}
            staging_root = ubd / ".update_staging" / f"upd_{uuid.uuid4().hex[:8]}"
            staging_root.mkdir(parents=True, exist_ok=True)
            archive_path = staging_root / asset_name
            ok_dl, dl_err = _download_verified_file(
                str(asset["download_url"]),
                archive_path,
                expected_sha256,
                repo=DEFAULT_UPDATE_REPO,
            )
            if not ok_dl:
                return {"ok": False, "code": "DOWNLOAD_FAILED", "error": dl_err}
            dl_dir = Path.home() / "Downloads"
            dl_dir.mkdir(parents=True, exist_ok=True)
            tag_safe = re.sub(r"[^A-Za-z0-9._-]", "_", str(info.get("tag_name") or info["latest_version"]))
            final_dmg = dl_dir / f"DigitalLogicAgent-{tag_safe}.dmg"
            idx = 1
            while final_dmg.exists():
                final_dmg = dl_dir / f"DigitalLogicAgent-{tag_safe}-{idx}.dmg"
                idx += 1
            shutil.move(str(archive_path), str(final_dmg))
            opened_ok = False
            try:
                op_res = subprocess.run(
                    ["open", str(final_dmg)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                )
                opened_ok = op_res.returncode == 0
            except Exception:
                opened_ok = False
            return {
                "ok": True,
                "mode": "macos_dmg",
                "restarting": False,
                "opened": opened_ok,
                "target_version": info["latest_version"],
                "sha256": expected_sha256,
                "saved_path": str(final_dmg),
                "message": (
                    f"已完成 v{info['latest_version']} SHA-256 校验并请求系统打开镜像（{final_dmg.name}），请拖入 Applications 完成升级。"
                    if opened_ok
                    else f"已完成 v{info['latest_version']} SHA-256 校验并保存至 {final_dmg}，请手动双击打开安装。"
                ),
            }

        return {"ok": False, "code": "UNSUPPORTED_ENV", "error": "当前系统不支持自动更新"}
    except Exception as exc:
        return {"ok": False, "code": "INTERNAL_ERROR", "error": f"自动更新异常：{exc}"}
    finally:
        if staging_root is not None and not keep_staging_for_helper:
            shutil.rmtree(staging_root, ignore_errors=True)
        if not keep_staging_for_helper:
            with _UPDATE_LOCK:
                _UPDATE_IN_PROGRESS = False
            if callable(on_unlock):
                try:
                    on_unlock()
                except Exception:
                    pass


def _set_cli_flag(args_list: list[str], flag: str, value: str) -> list[str]:
    out = list(args_list)
    for i in range(len(out)):
        if out[i] == flag and i + 1 < len(out):
            out[i + 1] = value
            return out
    out.extend([flag, value])
    return out


def get_strata_setup_guide() -> dict[str, Any]:
    """Return curated official download links, install commands, and tuned server.example.json template.

    Kept on the Python side so web/index.html stays 100% free of hardcoded external URLs while the
    Settings UI can still open official download pages on explicit user click.
    """
    server_template = {
        "arch": "qwen4",
        "backend": "cuda",
        "exe": "<path-to-strata>/strata.exe",
        "cwd": "<path-to-strata-workspace>",
        "tokenizer": "<path-to-pack>/tokenizer",
        "model_name": "qwen4-35b-a3b-compact",
        "data_dir": "<path-to-strata-workspace>/state",
        "log": "<path-to-strata-workspace>/state/strata.engine.log",
        "host": "127.0.0.1",
        "port": 8080,
        "parallel": 1,
        "open_browser": False,
        "effort": "high",
        "drafting": "off",
        "reasoning_loop_recovery": "recover",
        "sampling": {"presence_penalty": 0.5},
        "args": [
            "--pack", "<path-to-pack>",
            "--native", "<path-to-models>/Qwen4-35B-A3B-Compact.strata",
            "--ple-gguf", "<path-to-models>/Qwen4-35B-A3B-PLE-Q4.gguf",
            "--expert-cache", "auto",
            "--max-context", "131072",
            "--kv", "q4_0",
            "--kv-resident", "20480",
            "--prefill", "2048",
            "--ple-io", "direct",
            "--vram-reserve-mib", "700",
            "--prompt-cache", "4",
            "--conversation-cache-mib", "0",
        ],
        "vision": {"gpu": False, "max_tokens": 1024},
        "env": {
            "STRATA_NATIVE_DENSE_ARENA": "1",
            "STRATA_RAM_KEEP_GIB": "5",
            "STRATA_Q4S_PCIE_TIER": "0",
            "STRATA_PREFILL_WARM": "1",
        },
    }
    return {
        "ok": True,
        "links": {
            "strata_releases": "https://github.com/Niko1221/Strata/releases",
            "model_modelscope": "https://www.modelscope.cn/models/strata-engine/Qwen4-35B-A3B-Strata",
            "model_huggingface": "https://huggingface.co/strata-engine/Qwen4-35B-A3B-Strata",
            "app_releases": f"https://github.com/{DEFAULT_UPDATE_REPO}/releases",
        },
        "commands": {
            "install_windows": "irm -TimeoutSec 120 https://github.com/Niko1221/Strata/releases/latest/download/install.ps1 | iex",
            "install_macos": "curl -fsSL https://github.com/Niko1221/Strata/releases/latest/download/install.sh | sh",
            "launch_interactive": "strata launch",
        },
        "required_files": [
            "Qwen4-35B-A3B-Compact.strata (~11.5 GB)",
            "Qwen4-35B-A3B-PLE-Q4.gguf (~11.0 GB)",
        ],
        "server_example_json": json.dumps(server_template, ensure_ascii=False, indent=2),
    }


def apply_strata_server_config(
    strata_cfg: dict[str, Any],
    *,
    restart_and_verify: bool = False,
) -> dict[str, Any]:
    """Safely patch an existing Strata server*.json with typed whitelisted fields + automatic .last_good backup.

    Security boundary (P0-B): Never executes arbitrary shell scripts or user-supplied commands from HTTP settings.
    """
    cfg_path_s = str(strata_cfg.get("server_config_path") or "").strip()
    if not cfg_path_s:
        return {
            "ok": True,
            "applied_to_file": False,
            "message": "已保存参数到应用设置（未指定本机 Strata server.json 路径，参数将在你配置路径或手动启动 Strata 时生效）。",
        }

    cfg_path = Path(cfg_path_s).expanduser().resolve()
    if not cfg_path.is_file() or cfg_path.suffix.lower() != ".json" or "server" not in cfg_path.name.lower():
        return {"ok": False, "error": "安全校验未通过：仅允许修改已存在的 Strata server*.json 配置文件"}

    try:
        orig_text = cfg_path.read_text(encoding="utf-8")
        srv_json = json.loads(orig_text)
        if not isinstance(srv_json, dict) or ("args" not in srv_json and "port" not in srv_json):
            return {"ok": False, "error": "目标 JSON 不是有效的 Strata server.json 配置文件"}
    except Exception as exc:
        return {"ok": False, "error": f"读取 Strata 配置文件失败：{exc}"}

    backup_path = cfg_path.with_suffix(cfg_path.suffix + ".last_good")
    backup_path.write_text(orig_text, encoding="utf-8")

    # Apply strictly typed, whitelisted fields ONLY (never raw shell strings!)
    srv_json["port"] = int(strata_cfg.get("port") or srv_json.get("port") or 8080)
    srv_json["reasoning_loop_recovery"] = str(strata_cfg.get("reasoning_loop_recovery") or "recover")
    sampling = dict(srv_json.get("sampling") or {}) if isinstance(srv_json.get("sampling"), dict) else {}
    sampling["presence_penalty"] = float(strata_cfg.get("presence_penalty", 0.5))
    srv_json["sampling"] = sampling

    args_list = [str(x) for x in (srv_json.get("args") or [])] if isinstance(srv_json.get("args"), list) else []
    args_list = _set_cli_flag(args_list, "--max-context", str(int(strata_cfg.get("max_context") or 131072)))
    args_list = _set_cli_flag(args_list, "--kv", str(strata_cfg.get("kv_type") or "q4_0"))
    args_list = _set_cli_flag(args_list, "--kv-resident", str(int(strata_cfg.get("kv_resident") or 20480)))
    args_list = _set_cli_flag(args_list, "--prefill", str(int(strata_cfg.get("prefill_chunk") or 2048)))
    args_list = _set_cli_flag(args_list, "--vram-reserve-mib", str(int(strata_cfg.get("vram_reserve_mib") or 700)))
    args_list = _set_cli_flag(args_list, "--ple-io", str(strata_cfg.get("ple_io") or "direct"))
    srv_json["args"] = args_list

    if isinstance(srv_json.get("vision"), dict):
        srv_json["vision"]["gpu"] = not bool(strata_cfg.get("vision_cpu", True))

    env_map = dict(srv_json.get("env") or {}) if isinstance(srv_json.get("env"), dict) else {}
    env_map["STRATA_RAM_KEEP_GIB"] = str(int(strata_cfg.get("ram_keep_gib") or 5))
    env_map["STRATA_Q4S_PCIE_TIER"] = str(int(strata_cfg.get("pcie_tier") or 0))
    srv_json["env"] = env_map

    tmp_p = cfg_path.with_suffix(cfg_path.suffix + ".tmp")
    tmp_p.write_text(json.dumps(srv_json, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_p, cfg_path)

    return {
        "ok": True,
        "applied_to_file": True,
        "backup_path": str(backup_path),
        "message": "已将新参数安全写入 Strata 配置文件并备份 .last_good（重启本地 Strata 后生效）。",
    }
