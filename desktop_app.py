"""Native cross-platform desktop entrypoint for Digital Logic Agent (Windows WebView2 & macOS WKWebView).

Launches the local Python EDA backend on a random ephemeral loopback port with a per-launch
cryptographic session token, then hosts the offline workbench inside a native OS desktop window
(zero external browser tabs, zero console windows).

Features:
  - Optional local-disk-only `desktop_config.json` next to the executable (never writable via HTTP):
      * `data_dir`: override persistent data/outputs directory (e.g., reuse an existing local workspace)
      * `auto_start_strata`: silently start a local managed Strata launcher in the background if offline
      * `managed_strata_cmd`: path to local Strata launcher script (`.cmd`/`.bat`/`.sh`)
      * `managed_strata_profile`: profile argument passed to launcher (default `"128k"`)
  - Native Windows system tray (`NotifyIcon`) with configurable close confirmation:
      * Click `×` -> asks whether to minimize to tray (keep local model warm) or exit & release model
      * Supports "remember my choice" persisted in `settings.json` (`desktop.close_action`)
"""

from __future__ import annotations

import argparse
import ctypes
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
    server = app.FastLoopbackHTTPServer(("127.0.0.1", 0), app.AgentHTTPHandler)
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
            if stop_event.is_set():
                return
            acquired = app._update_strata_lease_file(
                "acquire",
                owns_strata=False,
                cmd_path=cmd_path,
                profile=profile,
            )
            with lease_lock:
                if lease_state.get("released"):
                    should_undo = bool(acquired)
                else:
                    should_undo = False
                    lease_state["acquired"] = bool(acquired)
                    lease_state["owns_strata"] = False
                    lease_state["cmd_path"] = cmd_path
                    lease_state["profile"] = profile
            if should_undo:
                app._update_strata_lease_file("release", owns_strata=False, cmd_path=cmd_path, profile=profile)
                return
            app._set_managed_strata_status("ready", "")
            return

        if stop_event.is_set():
            return
        app._set_managed_strata_status("starting", "正在后台静默启动本地 Strata...")
        acquired = app._update_strata_lease_file(
            "acquire",
            owns_strata=True,
            cmd_path=cmd_path,
            profile=profile,
        )
        if not acquired:
            app._set_managed_strata_status("failed", "无法获取 Strata 租约锁")
            return
        with lease_lock:
            if lease_state.get("released") or stop_event.is_set():
                should_undo = True
            else:
                should_undo = False
                lease_state["acquired"] = True
                lease_state["owns_strata"] = True
                lease_state["cmd_path"] = cmd_path
                lease_state["profile"] = profile
        if should_undo:
            app._update_strata_lease_file("release", owns_strata=True, cmd_path=cmd_path, profile=profile)
            app._set_managed_strata_status("idle", "")
            return

        ok, err = app._start_strata_runtime(cmd_path, profile, timeout=120.0, cancel_event=stop_event)
        if stop_event.is_set():
            app._set_managed_strata_status("idle", "")
            return
        if ok:
            app._MODEL_CACHE["ts"] = 0.0
            app._set_managed_strata_status("ready", "")
        else:
            # Release lease immediately on startup failure so we never hold a dead ownership record
            with lease_lock:
                should_rel = bool(lease_state.get("acquired") and not lease_state.get("released"))
                if should_rel:
                    lease_state["acquired"] = False
                    lease_state["owns_strata"] = False
            if should_rel:
                app._update_strata_lease_file(
                    "release_and_stop",
                    owns_strata=True,
                    cmd_path=cmd_path,
                    profile=profile,
                )
            app._set_managed_strata_status("failed", err or "本地 Strata 启动失败")

    th = threading.Thread(target=_worker, name="dla-managed-strata-boot", daemon=True)
    th.start()
    return th


class _WindowsTrayController:
    """Thread-safe native WinForms NotifyIcon tray controller (zero extra pip dependencies)."""

    def __init__(self, window: Any, force_exit: threading.Event, on_request_exit) -> None:
        self._window = window
        self._force_exit = force_exit
        self._on_request_exit = on_request_exit
        self._lock = threading.Lock()
        self._form: Any = None
        self._tray: Any = None
        self._menu: Any = None
        self._icon: Any = None
        self._hicon: int = 0
        self._bold_font: Any = None
        self._session_ending_handler: Any = None
        self._disposed = False
        self._balloon_shown = False
        self._ready = False

    @property
    def is_ready(self) -> bool:
        return self._ready and not self._disposed

    def attach(self) -> bool:
        if platform.system() != "Windows":
            return False
        try:
            import clr  # type: ignore
            clr.AddReference("System.Windows.Forms")
            clr.AddReference("System.Drawing")
            import System  # type: ignore
            import System.Drawing as Drawing  # type: ignore
            import System.Windows.Forms as WinForms  # type: ignore
            import webview.platforms.winforms as wf  # type: ignore
        except Exception:
            return False

        form = None
        for _ in range(50):
            form = wf.BrowserView.instances.get(self._window.uid)
            if form is not None:
                break
            time.sleep(0.05)
        if form is None:
            return False
        self._form = form

        def _init_on_ui() -> None:
            if self._disposed:
                return
            # Draw crisp 32x32 DIP-IC icon programmatically (no external .ico asset dependency)
            bmp = Drawing.Bitmap(32, 32)
            g = Drawing.Graphics.FromImage(bmp)
            try:
                g.Clear(Drawing.Color.Transparent)
                pin_brush = Drawing.SolidBrush(Drawing.Color.FromArgb(255, 148, 163, 184))
                for y in (6, 12, 18, 24):
                    g.FillRectangle(pin_brush, 1, y, 5, 2)
                    g.FillRectangle(pin_brush, 26, y, 5, 2)
                body_brush = Drawing.SolidBrush(Drawing.Color.FromArgb(255, 15, 23, 42))
                border_pen = Drawing.Pen(Drawing.Color.FromArgb(255, 56, 189, 248), 2.0)
                g.FillRectangle(body_brush, 6, 3, 20, 26)
                g.DrawRectangle(border_pen, 6, 3, 20, 26)
                # Subtle cyan notch + logic wave mark inside chip body
                accent_pen = Drawing.Pen(Drawing.Color.FromArgb(255, 56, 189, 248), 2.0)
                g.DrawArc(accent_pen, 13, 1, 6, 5, 0, 180)
                g.DrawLine(accent_pen, 10, 20, 14, 20)
                g.DrawLine(accent_pen, 14, 20, 14, 12)
                g.DrawLine(accent_pen, 14, 12, 19, 12)
                g.DrawLine(accent_pen, 19, 12, 19, 20)
                g.DrawLine(accent_pen, 19, 20, 22, 20)
                pin_brush.Dispose()
                body_brush.Dispose()
                border_pen.Dispose()
                accent_pen.Dispose()
                hicon = int(bmp.GetHicon().ToInt64())
            finally:
                g.Dispose()
                bmp.Dispose()

            self._hicon = hicon
            self._icon = Drawing.Icon.FromHandle(System.IntPtr(hicon))
            try:
                form.Icon = self._icon.Clone()
            except Exception:
                pass

            menu = WinForms.ContextMenuStrip()
            show_item = WinForms.ToolStripMenuItem("显示主窗口")
            try:
                self._bold_font = Drawing.Font(show_item.Font, Drawing.FontStyle.Bold)
                show_item.Font = self._bold_font
            except Exception:
                pass
            exit_item = WinForms.ToolStripMenuItem("完全退出（释放本地模型）")

            def _on_show_click(_sender, _args) -> None:
                self._show_on_ui()

            def _on_exit_click(_sender, _args) -> None:
                # Defer exit & menu disposal until ToolStripMenuItem.Click unwinds (avoids ObjectDisposedException)
                try:
                    if self._form is not None and not self._form.IsDisposed:
                        self._form.BeginInvoke(System.Action(self._on_request_exit))
                        return
                except Exception:
                    pass
                threading.Timer(0.02, self._on_request_exit).start()

            show_item.Click += _on_show_click
            exit_item.Click += _on_exit_click
            menu.Items.Add(show_item)
            menu.Items.Add(WinForms.ToolStripSeparator())
            menu.Items.Add(exit_item)

            tray = WinForms.NotifyIcon()
            tray.Icon = self._icon
            tray.Text = "数电实验离线助手"
            tray.ContextMenuStrip = menu
            tray.Visible = True

            def _on_mouse_click(_sender, args) -> None:
                if args.Button == WinForms.MouseButtons.Left:
                    self._show_on_ui()

            def _on_double_click(_sender, _args) -> None:
                self._show_on_ui()

            tray.MouseClick += _on_mouse_click
            tray.DoubleClick += _on_double_click

            # Never block confirmed Windows OS shutdown / logoff (use SessionEnded so a cancelled shutdown
            # doesn't permanently kill the tray!)
            try:
                import Microsoft.Win32 as Win32  # type: ignore

                def _on_session_ended(_sender, _args) -> None:
                    self._force_exit.set()

                self._session_ending_handler = _on_session_ended
                Win32.SystemEvents.SessionEnded += _on_session_ended
            except Exception:
                pass

            def _on_form_closing(_sender, args) -> None:
                try:
                    if args.CloseReason in (
                        WinForms.CloseReason.WindowsShutDown,
                        WinForms.CloseReason.TaskManagerClosing,
                        WinForms.CloseReason.ApplicationExitCall,
                    ):
                        # pywebview's own FormClosing handler runs earlier in FIFO order and may have set
                        # args.Cancel = True; override Cancel back to False and clean up immediately!
                        self._force_exit.set()
                        args.Cancel = False
                        self.dispose()
                except Exception:
                    pass

            form.FormClosing += _on_form_closing

            self._menu = menu
            self._tray = tray
            self._ready = True

        try:
            form.Invoke(System.Action(_init_on_ui))
            if not self._ready:
                self.dispose()
            return self._ready
        except Exception:
            self.dispose()
            return False

    def _show_on_ui(self) -> None:
        if self._disposed or self._form is None:
            return
        try:
            import System.Windows.Forms as WinForms  # type: ignore

            self._form.Show()
            self._form.ShowInTaskbar = True
            if self._form.WindowState == WinForms.FormWindowState.Minimized:
                self._form.WindowState = WinForms.FormWindowState.Normal
            self._form.Activate()
            self._form.BringToFront()
        except Exception:
            try:
                self._window.show()
            except Exception:
                pass

    def show_window(self) -> None:
        if self._disposed or self._form is None:
            return
        try:
            import System  # type: ignore

            if self._form.InvokeRequired:
                self._form.BeginInvoke(System.Action(self._show_on_ui))
            else:
                self._show_on_ui()
        except Exception:
            pass

    def hide_to_tray(self) -> None:
        if not self.is_ready or self._form is None:
            return

        def _do_hide() -> None:
            if self._disposed or self._form is None:
                return
            try:
                import System.Windows.Forms as WinForms  # type: ignore

                self._form.Hide()
                self._form.ShowInTaskbar = False
                if not self._balloon_shown and self._tray is not None:
                    self._balloon_shown = True
                    self._tray.ShowBalloonTip(
                        2500,
                        "数电实验离线助手",
                        "已最小化到系统托盘，点击图标可随时恢复；右键可完全退出并释放模型。",
                        WinForms.ToolTipIcon.Info,
                    )
            except Exception:
                try:
                    self._window.hide()
                except Exception:
                    pass

        try:
            import System  # type: ignore

            if self._form.InvokeRequired:
                self._form.BeginInvoke(System.Action(_do_hide))
            else:
                _do_hide()
        except Exception:
            pass

    def dispose(self) -> None:
        with self._lock:
            if self._disposed:
                return
            self._disposed = True
            self._ready = False

        def _do_dispose() -> None:
            if self._session_ending_handler is not None:
                try:
                    import Microsoft.Win32 as Win32  # type: ignore

                    Win32.SystemEvents.SessionEnded -= self._session_ending_handler
                except Exception:
                    pass
                self._session_ending_handler = None
            try:
                if self._tray is not None:
                    self._tray.Visible = False
                    self._tray.Icon = None
                    self._tray.Dispose()
            except Exception:
                pass
            try:
                if self._menu is not None:
                    self._menu.Dispose()
            except Exception:
                pass
            try:
                if self._bold_font is not None:
                    self._bold_font.Dispose()
            except Exception:
                pass
            try:
                if self._icon is not None:
                    self._icon.Dispose()
            except Exception:
                pass
            if self._hicon:
                try:
                    destroy_icon = ctypes.windll.user32.DestroyIcon
                    destroy_icon.argtypes = [ctypes.c_void_p]
                    destroy_icon.restype = ctypes.c_bool
                    destroy_icon(ctypes.c_void_p(self._hicon))
                except Exception:
                    pass
                self._hicon = 0
            self._tray = None
            self._menu = None
            self._bold_font = None
            self._icon = None

        try:
            import System  # type: ignore

            if self._form is not None and not self._form.IsDisposed and self._form.IsHandleCreated:
                if self._form.InvokeRequired:
                    self._form.Invoke(System.Action(_do_dispose))
                else:
                    _do_dispose()
                return
        except Exception:
            pass
        _do_dispose()


def _wait_if_install_update_in_progress() -> None:
    """On frozen Windows launches (not spawned by the updater itself), wait if an install-dir update swap holds the mutex."""
    if platform.system() != "Windows" or not getattr(sys, "frozen", False):
        return
    if str(os.environ.get("DLA_UPDATE_READY_FILE") or "").strip():
        # Updater helper intentionally holds this mutex while verifying our startup health!
        return
    try:
        mutex_name = runtime_config._install_dir_mutex_name(runtime_config.resolve_install_dir())
        kernel32 = ctypes.windll.kernel32
        h = kernel32.CreateMutexW(None, False, mutex_name)
        if not h:
            return
        try:
            rc = kernel32.WaitForSingleObject(h, 20000)
            if rc in (0, 0x80):
                kernel32.ReleaseMutex(h)
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        pass


def main() -> int:
    if "--check-runtime" in sys.argv[1:]:
        # Exercise the bundled interpreter without starting the server, model or GUI.
        try:
            import ssl
            import webview
            import msi_synth
            import design_blocks
            import selector_synth
            if "--check-designs" in sys.argv[1:]:
                import xml.etree.ElementTree as ET
                for tid in ("exp3", "exp7"):
                    text = next(t["summary"] for t in app.prompts.LAB_TEMPLATES if t["id"] == tid)
                    sess = app._new_session_fields()
                    sess.update(initial_user_request=text, inventory_overrides={"__ALL_IC__": 4, "SEG7_CC": 4})
                    app._sync_task_checklist(sess, text)
                    batch = app._try_sop_design(sess, text, "light")
                    if not batch or len(batch[0]["completed_boards"]) != 2:
                        return 4
                    for board in batch[0]["completed_boards"]:
                        ET.fromstring(board["svg"])
            ctx = app._safe_ssl_context()
            runtime_config._safe_https_opener()
            if not ctx.check_hostname or ctx.verify_mode != ssl.CERT_REQUIRED:
                return 2
            if not app.WEB_INDEX.is_file() or not callable(webview.create_window):
                return 3
        except Exception:
            return 1
        return 0
    _wait_if_install_update_in_progress()
    auth_token = secrets.token_urlsafe(24)
    server, port = _start_backend_server(auth_token)
    url = f"http://127.0.0.1:{port}/?token={auth_token}"

    stop_event = threading.Event()
    force_exit = threading.Event()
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
            app._DESKTOP_CONTROLLER.clear()
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass

    def _release_strata_once() -> None:
        stop_event.set()
        if strata_thread is not None and strata_thread.is_alive():
            strata_thread.join(timeout=40.0)
        with lease_lock:
            if lease_state["released"]:
                return
            lease_state["released"] = True
            acquired = bool(lease_state["acquired"])
            owns = bool(lease_state["owns_strata"])
            cmd_path = str(lease_state["cmd_path"] or "")
            profile = str(lease_state["profile"] or "128k")
        if acquired:
            # Always use release_and_stop so if an earlier owner exited while we were still active
            # (multi-instance managed handoff), the last remaining instance cleanly stops Strata!
            app._update_strata_lease_file(
                "release_and_stop",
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

    tray_holder: dict[str, _WindowsTrayController | None] = {"ctrl": None}

    def _request_exit() -> None:
        force_exit.set()
        tctrl = tray_holder.get("ctrl")
        if tctrl is not None:
            tctrl.dispose()
        try:
            window.destroy()
        except Exception:
            pass

    def _hide_to_tray() -> None:
        tctrl = tray_holder.get("ctrl")
        if tctrl is not None and tctrl.is_ready:
            tctrl.hide_to_tray()

    def _owns_strata_now() -> bool:
        with lease_lock:
            return bool(lease_state.get("owns_strata"))

    with app._CLIENT_LOCK:
        app._DESKTOP_CONTROLLER.clear()
        app._DESKTOP_CONTROLLER.update({
            "is_desktop": True,
            "tray_supported": False,
            "hide_to_tray": _hide_to_tray,
            "exit_app": _request_exit,
            "owns_strata_fn": _owns_strata_now,
        })

    page_loaded = threading.Event()
    prompt_lock = threading.Lock()
    prompt_inflight: dict[str, Any] = {"active": False, "ts": 0.0}

    def _on_loaded() -> None:
        page_loaded.set()
        # P0-02: Only write updater startup-health marker AFTER backend + WebView2 page actually loaded!
        ready_marker = str(os.environ.get("DLA_UPDATE_READY_FILE") or "").strip()
        if ready_marker:
            try:
                Path(ready_marker).write_text(runtime_config.APP_VERSION, encoding="ascii")
            except Exception:
                pass

    def _on_closing() -> bool:
        if force_exit.is_set():
            tctrl = tray_holder.get("ctrl")
            if tctrl is not None:
                tctrl.dispose()
            return True
        tctrl = tray_holder.get("ctrl")
        if tctrl is None or not tctrl.is_ready:
            return True

        cfg = runtime_config.load_settings(app.USER_BASE_DIR)
        close_action = str(((cfg.get("desktop") or {}).get("close_action")) or "ask").strip().lower()
        if close_action == "exit":
            force_exit.set()
            tctrl.dispose()
            return True
        if close_action == "minimize_to_tray":
            tctrl.hide_to_tray()
            return False

        # If WebView2 page hasn't finished loading yet, exit directly instead of stalling!
        if not page_loaded.is_set():
            force_exit.set()
            tctrl.dispose()
            return True

        now_m = time.monotonic()
        with prompt_lock:
            if prompt_inflight["active"]:
                # Recovery guard (P1-03): if a previous evaluate_js hung > 4s, let the user exit cleanly!
                if now_m - float(prompt_inflight["ts"] or 0.0) > 4.0:
                    force_exit.set()
                    tctrl.dispose()
                    return True
                return False
            prompt_inflight["active"] = True
            prompt_inflight["ts"] = now_m

        # Trigger in-app close confirmation modal asynchronously so WinForms UI thread never deadlocks.
        def _open_modal_js() -> None:
            try:
                if force_exit.is_set():
                    return
                opened = window.evaluate_js(
                    "Boolean(window.__dlaOpenClosePrompt && (window.__dlaOpenClosePrompt(), true))"
                )
                if not opened and not force_exit.is_set():
                    _request_exit()
            except Exception:
                if not force_exit.is_set():
                    _request_exit()
            finally:
                with prompt_lock:
                    prompt_inflight["active"] = False

        threading.Thread(target=_open_modal_js, name="dla-close-prompt", daemon=True).start()
        return False

    def _on_started() -> None:
        if platform.system() == "Windows":
            ctrl = _WindowsTrayController(window, force_exit, _request_exit)
            if ctrl.attach():
                tray_holder["ctrl"] = ctrl
                with app._CLIENT_LOCK:
                    app._DESKTOP_CONTROLLER["tray_supported"] = True

    window.events.loaded += _on_loaded
    window.events.closing += _on_closing
    window.events.closed += _shutdown_server_once

    sys_name = platform.system()
    gui_backend = "edgechromium" if sys_name == "Windows" else ("cocoa" if sys_name == "Darwin" else None)
    try:
        if gui_backend:
            webview.start(func=_on_started, gui=gui_backend, debug=False)
        else:
            webview.start(func=_on_started, debug=False)
    finally:
        tctrl = tray_holder.get("ctrl")
        if tctrl is not None:
            tctrl.dispose()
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
