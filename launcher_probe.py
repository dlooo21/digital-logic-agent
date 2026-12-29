"""Zero-dependency Windows launcher probe for Digital Logic Lab Offline Agent.

Invoked by `数电实验助手.cmd` so cmd.exe never embeds fragile multi-line python -c
blocks and shares the same Windows named mutex used by `app.py` for Strata leases.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import time
import urllib.error
import urllib.request

NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
STRATA_MUTEX_NAME = "Local\\DigitalLogicAgentStrataLease"


def _acquire_named_mutex(timeout_ms: int = 12000) -> int:
    if os.name != "nt":
        return 0
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, STRATA_MUTEX_NAME)
        if not handle:
            return 0
        rc = kernel32.WaitForSingleObject(handle, int(timeout_ms))
        if rc in (0, 0x80):  # WAIT_OBJECT_0 or WAIT_ABANDONED
            return int(handle)
        kernel32.CloseHandle(handle)
    except Exception:
        pass
    return 0


def _release_named_mutex(handle: int) -> None:
    if os.name != "nt" or not handle:
        return
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.ReleaseMutex(handle)
        kernel32.CloseHandle(handle)
    except Exception:
        pass


def cmd_activate(port: str) -> int:
    url = f"http://127.0.0.1:{port}/api/activate"
    req = urllib.request.Request(
        url,
        data=b'{"lease_seconds":25}',
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with NO_PROXY.open(req, timeout=1.5) as resp:
            return 0 if resp.status == 200 else 1
    except urllib.error.HTTPError as exc:
        if exc.code in (409, 503):
            try:
                body = json.loads(exc.read().decode("utf-8", "replace"))
                if isinstance(body, dict) and body.get("reloading") and body.get("owns_strata"):
                    return 3
            except Exception:
                pass
            return 2
        return 1
    except Exception:
        return 1


def cmd_wait_exit(port: str, max_seconds: float = 12.0) -> int:
    url = f"http://127.0.0.1:{port}/api/live"
    deadline = time.monotonic() + max_seconds
    while time.monotonic() < deadline:
        try:
            with NO_PROXY.open(url, timeout=0.6):
                pass
        except urllib.error.HTTPError:
            # 503 draining means the old process is still exiting; keep waiting.
            pass
        except Exception:
            break
        time.sleep(0.2)
    # Wait briefly for any in-flight Strata stop holding the cross-process mutex to finish.
    h = _acquire_named_mutex(timeout_ms=15000)
    _release_named_mutex(h)
    return 0


def cmd_check_strata(url: str = "http://127.0.0.1:8080/v1/models") -> int:
    # Synchronize with any exiting app.py holding the Strata stop mutex before probing 8080.
    h = _acquire_named_mutex(timeout_ms=15000)
    try:
        with NO_PROXY.open(url, timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        models = data.get("data")
        if isinstance(models, list) and models and isinstance(models[0], dict) and str(models[0].get("id", "")).strip():
            return 0
        return 1
    except Exception:
        return 1
    finally:
        _release_named_mutex(h)


def cmd_wait_live(port: str, max_seconds: float = 8.0) -> int:
    url = f"http://127.0.0.1:{port}/api/live"
    deadline = time.monotonic() + max_seconds
    while time.monotonic() < deadline:
        try:
            with NO_PROXY.open(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return 0
        except Exception:
            pass
        time.sleep(0.2)
    return 1


def main() -> int:
    if len(sys.argv) < 2:
        return 2
    action = sys.argv[1].strip().lower()
    if action == "activate" and len(sys.argv) >= 3:
        return cmd_activate(sys.argv[2])
    if action == "wait-exit" and len(sys.argv) >= 3:
        return cmd_wait_exit(sys.argv[2])
    if action == "check-strata":
        return cmd_check_strata(sys.argv[2] if len(sys.argv) >= 3 else "http://127.0.0.1:8080/v1/models")
    if action == "wait-live" and len(sys.argv) >= 3:
        return cmd_wait_live(sys.argv[2])
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
