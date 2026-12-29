"""Native cross-platform desktop entrypoint for Digital Logic Agent (Windows WebView2 & macOS WKWebView).

Launches the local Python EDA backend on a random ephemeral loopback port with a per-launch
cryptographic session token, then hosts the offline workbench inside a native OS desktop window
(zero external browser tabs, zero console windows).

Supports optional local-disk-only `desktop_config.json` next to the executable (never writable via HTTP):
  - `data_dir`: override persistent data/outputs directory (e.g., reuse an existing local workspace)
  - `auto_start_strata`: silently start a local managed Strata launcher in the background if offline
  - `managed_strata_cmd`: path to local Strata launcher script (`.cmd`/`.bat`/`.sh`)
  - `managed_strata_profile`: profile argument passed to launcher (default `"128k"`)
"""

from __future__ import annotations

import argparse
import os
import platform
import secrets
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

# Force OS-standard AppData / Application Support persistence in desktop mode by default
os.environ.setdefault("DLA_DESKTOP_MODE", "1")

import runtime_config  # noqa: E402


def _parse_early_cli_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--data-dir", default="")
    args, _ = parser.parse_known_args(argv)
    return args


def _apply_sidecar_env_before_app_import(argv: list[str]) -> dict[str, Any]:
    """Resolve optional `--data-dir` / sibling `desktop_config.json` BEFORE importing `app` and `user_store`."""
    cli = _parse_early_cli_args(argv)
    sidecar = runtime_config.load_desktop_sidecar_config()
    chosen_data_dir = str(cli.data_dir or "").strip() or str(sidecar.get("data_dir") or "").strip()
    if chosen_data_dir and not str(os.environ.get("DLA_DATA_DIR") or "").strip():
        os.environ["DLA_DATA_DIR"] = str(Path(chosen_data_dir).expanduser().resolve())
    return sidecar


_SIDECAR_CFG = _apply_sidecar_env_before_app_import(sys.argv[1:])

import app  # noqa: E402


def _start_backend_server(auth_token: str) -> tuple[ThreadingHTTPServer, int]:
    app._AUTH_TOKEN = auth_token
    app._CLI_STRATA_OVERRIDE = False
    app._STRATA_URL = app._active_llm_runtime()["base_url"]
    app.OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    with app._CLIENT_LOCK:
        app._CLIENT_STATE["started_at"] = time.monotonic()
        app._CLIENT_STATE["lifecycle"] = "running"
        app._CLIENT_STATE["activate_until"] = time.monotonic() + 30.0
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.AgentHTTPHandler)
    server.daemon_threads = True
    port = int(server.server_address[1])
    with app._CLIENT_LOCK:
        app._CLIENT_STATE["server_ref"] = server
    thread = threading.Thread(target=server.serve_forever, name="dla-http-backend", daemon=True)
    thread.start()
    return server, port


def _probe_strata_ready_quick(base_url: str, timeout: float = 2.0) -> bool:
    try:
        data = app._http_get_json(f"{base_url.rstrip('/')}/v1/models", timeout=timeout, use_proxy=False)
        models = data.get("data")
        return isinstance(models, list) and len(models) > 0
    except Exception:
        return False


def _launch_managed_strata_async(
    sidecar: dict[str, Any],
    stop_event: threading.Event,
    lease_state: dict[str, Any],
    lease_lock: threading.Lock,
) -> threading.Thread | None:
    if not sidecar.get("auto_start_strata"):
        return None
    cmd_path = str(sidecar.get("managed_strata_cmd") or "").strip()
    if not cmd_path or not Path(cmd_path).is_file():
        return None
    profile = str(sidecar.get("managed_strata_profile") or "128k").strip() or "128k"
    rt = app._active_llm_runtime()
    if rt.get("provider_mode") != "managed_strata":
        return None
    base_url = str(rt.get("base_url") or app.DEFAULT_STRATA_URL).rstrip("/")

    def _worker() -> None:
        if stop_event.is_set():
            return
        if _probe_strata_ready_quick(base_url, timeout=2.0):
            acquired = app._update_strata_lease_file(
                "acquire",
                owns_strata=False,
                cmd_path=cmd_path,
                profile=profile,
            )
            with lease_lock:
                lease_state["acquired"] = bool(acquired)
                lease_state["owns_strata"] = False
                lease_state["cmd_path"] = cmd_path
                lease_state["profile"] = profile
            app._set_managed_strata_status("ready", "")
            return

        app._set_managed_strata_status("starting", "正在后台静默启动本地 Strata...")
        acquired = app._update_strata_lease_file(
            "acquire",
            owns_strata=True,
            cmd_path=cmd_path,
            profile=profile,
        )
        with lease_lock:
            lease_state["acquired"] = bool(acquired)
            lease_state["owns_strata"] = True
            lease_state["cmd_path"] = cmd_path
            lease_state["profile"] = profile

        ok, err = app._start_strata_runtime(cmd_path, profile, timeout=120.0)
        if stop_event.is_set():
            app._set_managed_strata_status("idle", "")
            return
        if ok:
            app._MODEL_CACHE["ts"] = 0.0
            app._set_managed_strata_status("ready", "")
        else:
            app._set_managed_strata_status("failed", err or "本地 Strata 启动失败")

    th = threading.Thread(target=_worker, name="dla-managed-strata-boot", daemon=True)
    th.start()
    return th


def main() -> int:
    auth_token = secrets.token_urlsafe(24)
    server, port = _start_backend_server(auth_token)
    url = f"http://127.0.0.1:{port}/?token={auth_token}"

    stop_event = threading.Event()
    lease_lock = threading.Lock()
    lease_state: dict[str, Any] = {
        "acquired": False,
        "owns_strata": False,
        "cmd_path": "",
        "profile": "128k",
        "released": False,
    }
    strata_thread = _launch_managed_strata_async(_SIDECAR_CFG, stop_event, lease_state, lease_lock)

    cleanup_lock = threading.Lock()
    cleaned_server = False

    def _shutdown_server_once() -> None:
        nonlocal cleaned_server
        with cleanup_lock:
            if cleaned_server:
                return
            cleaned_server = True
        stop_event.set()
        with app._CLIENT_LOCK:
            app._CLIENT_STATE["lifecycle"] = "stopped"
            app._CLIENT_STATE["server_ref"] = None
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass

    def _release_strata_once() -> None:
        stop_event.set()
        if strata_thread is not None and strata_thread.is_alive():
            strata_thread.join(timeout=30.0)
        with lease_lock:
            if lease_state["released"]:
                return
            lease_state["released"] = True
            acquired = bool(lease_state["acquired"])
            owns = bool(lease_state["owns_strata"])
            cmd_path = str(lease_state["cmd_path"] or "")
            profile = str(lease_state["profile"] or "128k")
        if acquired:
            app._update_strata_lease_file(
                "release_and_stop" if owns else "release",
                owns_strata=owns,
                cmd_path=cmd_path,
                profile=profile,
            )

    try:
        import webview  # type: ignore
    except ImportError:
        # Graceful fallback only when invoked directly from Python source without pywebview installed
        import webbrowser

        print(
            f"[Digital Logic Agent] pywebview not installed; opening fallback browser on 127.0.0.1:{port}",
            flush=True,
        )
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            pass
        finally:
            _shutdown_server_once()
            _release_strata_once()
        return 0

    title = f"数电实验专精离线助手 v{runtime_config.APP_VERSION}"
    window = webview.create_window(
        title=title,
        url=url,
        width=1440,
        height=900,
        min_size=(1024, 680),
        resizable=True,
        confirm_close=False,
    )
    window.events.closed += _shutdown_server_once

    sys_name = platform.system()
    gui_backend = "edgechromium" if sys_name == "Windows" else ("cocoa" if sys_name == "Darwin" else None)
    try:
        if gui_backend:
            webview.start(gui=gui_backend, debug=False)
        else:
            webview.start(debug=False)
    finally:
        _shutdown_server_once()
        _release_strata_once()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        import traceback
        try:
            log_dir = runtime_config.resolve_user_base_dir()
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "desktop_crash.log").write_text(traceback.format_exc(), encoding="utf-8")
        except Exception:
            pass
        raise
