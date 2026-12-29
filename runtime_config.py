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
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

APP_VERSION = "0.2.0"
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


def is_desktop_runtime() -> bool:
    return bool(getattr(sys, "frozen", False) or os.environ.get("DLA_DESKTOP_MODE") == "1")


def resolve_app_dir() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resolve_install_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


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
        import ssl
        for env_k in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
            v = os.environ.get(env_k)
            if v and not os.path.exists(v):
                os.environ.pop(env_k, None)
        ssl_ctx = ssl.create_default_context()
        # Respect system proxy for external GitHub HTTPS requests
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl_ctx))
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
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
        elif sys_name == "darwin" and (al.endswith(".dmg") or ("mac" in al and al.endswith(".zip"))):
            recommended_asset = recommended_asset or item

    return {
        "ok": True,
        "current_version": current_version,
        "latest_version": tag.lstrip("vV") or current_version,
        "tag_name": tag,
        "has_update": has_update,
        "checked_at": checked_at,
        "repo": repo,
        "release_name": str(data.get("name") or tag),
        "release_url": str(data.get("html_url") or f"https://github.com/{repo}/releases"),
        "published_at": str(data.get("published_at") or ""),
        "notes": str(data.get("body") or "")[:2000],
        "recommended_asset": recommended_asset,
        "assets": assets_out[:12],
        "status": "update_available" if has_update else "up_to_date",
        "message": (
            f"发现新稳定版本 {tag}（当前 v{current_version}）"
            if has_update
            else f"当前已是最新稳定版（v{current_version}）"
        ),
    }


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
