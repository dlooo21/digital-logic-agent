"""Native cross-platform desktop entrypoint for Digital Logic Agent (Windows WebView2 & macOS WKWebView).

Launches the local Python EDA backend on a random ephemeral loopback port with a per-launch
cryptographic session token, then hosts the offline workbench inside a native OS desktop window
(zero external browser tabs, zero console windows).
"""

from __future__ import annotations

import os
import platform
import secrets
import sys
import threading
import time
from http.server import ThreadingHTTPServer

# Force OS-standard AppData / Application Support persistence in desktop mode
os.environ.setdefault("DLA_DESKTOP_MODE", "1")

import app  # noqa: E402
import runtime_config  # noqa: E402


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


def main() -> int:
    auth_token = secrets.token_urlsafe(24)
    server, port = _start_backend_server(auth_token)
    url = f"http://127.0.0.1:{port}/?token={auth_token}"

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
            server.shutdown()
            server.server_close()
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

    def _on_closed() -> None:
        with app._CLIENT_LOCK:
            app._CLIENT_STATE["lifecycle"] = "stopped"
            app._CLIENT_STATE["server_ref"] = None
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass

    window.events.closed += _on_closed

    sys_name = platform.system()
    gui_backend = "edgechromium" if sys_name == "Windows" else ("cocoa" if sys_name == "Darwin" else None)
    try:
        if gui_backend:
            webview.start(gui=gui_backend, debug=False)
        else:
            webview.start(debug=False)
    finally:
        _on_closed()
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
