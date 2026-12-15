r"""
Unified Windows System Tray & One-Command BEO HUD Launcher (Phase C3).

On launch:
1. Checks local Ollama availability (`auto_detect_ollama_models()`).
2. Starts `hud_server.py` on `127.0.0.1:8000` (skipping if `/health` is already HTTP 200)
   plus optional PyQt6 transparent overlay (`--with-overlay`).
3. Polls `http://127.0.0.1:8000/health` every 200ms until HTTP 200.
4. Opens frameless Edge/Chrome `--app=http://127.0.0.1:8000 --window-size=1440,900`.
5. Runs a `pystray` Windows system tray icon (`Open Beo HUD`, `Toggle Wake Word`,
   `Toggle Meeting Copilot`, `Open Telemetry`, `Quit Beo`), cleanly terminating all
   child ConPTY, MCP, overlay, and server processes on Quit or Ctrl+C.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import List, Optional

_ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT_DIR))

_HOST = "127.0.0.1"
_PORT = int(os.getenv("BEO_HUD_PORT", "8000"))
_BASE_URL = f"http://{_HOST}:{_PORT}"
_HEALTH_URL = f"{_BASE_URL}/health"


def resolve_venv_python() -> str:
    venv_py = _ROOT_DIR / ".venv" / "Scripts" / "python.exe"
    return str(venv_py) if venv_py.exists() else sys.executable


def check_ollama_health() -> List[str]:
    """Check local Ollama installed models without blocking if offline."""
    try:
        from Brain.router import ModelRouter
        models = ModelRouter.auto_detect_ollama_models(force_refresh=True)
        print(f"[StartBeo] Ollama health: {len(models)} local model(s) ready {models[:3]}")
        return models
    except Exception as exc:
        print(f"[StartBeo] Ollama unavailable: {exc}")
        return []


def is_health_ok(url: str = _HEALTH_URL, timeout: float = 0.6) -> bool:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def wait_for_health(url: str = _HEALTH_URL, timeout_sec: float = 20.0, poll_interval: float = 0.2) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if is_health_ok(url, timeout=0.5):
            return True
        time.sleep(poll_interval)
    return False


def find_browser_executable() -> Optional[str]:
    edge_candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("msedge") or "",
    ]
    for cand in edge_candidates:
        if cand and os.path.exists(cand):
            return cand

    chrome_candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("chrome") or "",
    ]
    for cand in chrome_candidates:
        if cand and os.path.exists(cand):
            return cand

    return None


def launch_browser(url: str = _BASE_URL) -> Optional[subprocess.Popen]:
    exe = find_browser_executable()
    if exe:
        return subprocess.Popen(
            [exe, f"--app={url}", "--window-size=1440,900"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    webbrowser.open(url)
    return None


def cleanup_children(procs: List[subprocess.Popen]) -> None:
    try:
        from UI.tray_runner import shutdown_all_children
        shutdown_all_children()
    except Exception:
        pass
    for p in procs:
        if p is None:
            continue
        try:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    p.kill()
        except Exception:
            pass


def build_tray_controller(hud_url: str = _BASE_URL, children: Optional[List[subprocess.Popen]] = None):
    """Build pystray.Icon menu controller (`Open Beo HUD`, `Toggle Wake Word`, `Toggle Meeting Copilot`, `Open Telemetry`, `Quit Beo`)."""
    import pystray
    from UI.tray_runner import build_beo_tray_image

    wake_state = {"enabled": True}
    proc_list = children if children is not None else []

    def _post_api(path: str):
        try:
            req = urllib.request.Request(f"{hud_url}{path}", method="POST", data=b"{}", headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=2.0):
                pass
        except Exception:
            pass

    def on_open_hud(_icon=None, _item=None):
        launch_browser(hud_url)

    def on_toggle_wake(_icon=None, _item=None):
        wake_state["enabled"] = not wake_state["enabled"]
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().update_hud(mic_active=wake_state["enabled"])
        except Exception:
            pass

    def on_toggle_copilot(_icon=None, _item=None):
        threading.Thread(target=_post_api, args=("/api/copilot/toggle",), daemon=True).start()

    def on_open_telemetry(_icon=None, _item=None):
        threading.Thread(target=_post_api, args=("/api/telemetry/open",), daemon=True).start()

    def on_quit(icon=None, _item=None):
        cleanup_children(proc_list)
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        os._exit(0)

    menu = pystray.Menu(
        pystray.MenuItem("Open Beo HUD", on_open_hud, default=True),
        pystray.MenuItem("Toggle Wake Word", on_toggle_wake),
        pystray.MenuItem("Toggle Meeting Copilot", on_toggle_copilot),
        pystray.MenuItem("Open Telemetry", on_open_telemetry),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit Beo", on_quit),
    )
    icon = pystray.Icon("BeoAssistant", build_beo_tray_image(), "BEO Spatial HUD", menu)
    return {
        "icon": icon,
        "menu": menu,
        "handlers": {
            "open_hud": on_open_hud,
            "toggle_wake": on_toggle_wake,
            "toggle_copilot": on_toggle_copilot,
            "open_telemetry": on_open_telemetry,
            "quit": on_quit,
        },
        "wake_state": wake_state,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Start BEO Spatial HUD + frameless browser window + tray")
    parser.add_argument("--verify", action="store_true", help="Verify server + HTML + /ws reachability then exit cleanly")
    parser.add_argument("--no-browser", action="store_true", help="Skip launching browser window")
    parser.add_argument("--with-overlay", action="store_true", help="Launch PyQt6 transparent click-through desktop overlay")
    parser.add_argument("--no-tray", action="store_true", help="Skip Windows system tray icon")
    args = parser.parse_args()

    children: List[subprocess.Popen] = []

    def _sig_handler(_sig, _frame):
        print("\n[StartBeo] Stopping child processes...")
        cleanup_children(children)
        sys.exit(0)

    signal.signal(signal.SIGINT, _sig_handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _sig_handler)

    try:
        check_ollama_health()

        if is_health_ok(_HEALTH_URL):
            print(f"[StartBeo] Server already healthy at {_HEALTH_URL} — skipping spawn.")
        else:
            py_exe = resolve_venv_python()
            hud_script = str(_ROOT_DIR / "hud_server.py")
            print(f"[StartBeo] Starting hud_server.py on {_BASE_URL}...")
            server_proc = subprocess.Popen(
                [py_exe, hud_script, "--host", _HOST, "--port", str(_PORT)],
                cwd=str(_ROOT_DIR),
            )
            children.append(server_proc)
            if not wait_for_health(_HEALTH_URL, timeout_sec=20.0, poll_interval=0.2):
                print(f"[StartBeo] Error: {_HEALTH_URL} did not become healthy in time.")
                cleanup_children(children)
                return 1
            print(f"[StartBeo] Health check OK (HTTP 200): {_HEALTH_URL}")

        if args.verify:
            import asyncio
            import json as _json
            import re as _re
            import websockets as _ws

            with urllib.request.urlopen(_BASE_URL, timeout=3.0) as r_root:
                html = r_root.read().decode("utf-8", errors="replace")
                print(f"[StartBeo] GET / -> HTTP {r_root.status} ({len(html)} bytes)")
                if r_root.status != 200 or "BEO" not in html:
                    return 1
            m_asset = _re.search(r'src="(/assets/[^"]+\.js)"', html)
            if not m_asset:
                print("[StartBeo] Error: built JS asset reference not found in index.html")
                return 1
            asset_url = f"{_BASE_URL}{m_asset.group(1)}"
            with urllib.request.urlopen(asset_url, timeout=3.0) as r_js:
                print(f"[StartBeo] GET {m_asset.group(1)} -> HTTP {r_js.status}")
                if r_js.status != 200:
                    return 1

            async def _ws_check():
                async with _ws.connect(f"ws://{_HOST}:{_PORT}/ws", open_timeout=3.0) as sock:
                    raw = await asyncio.wait_for(sock.recv(), timeout=3.0)
                    msg = _json.loads(raw)
                    print(f"[StartBeo] WS /ws -> {msg.get('type')} (state={msg.get('hud', {}).get('state')})")
                    return msg.get("type") == "snapshot"

            if not asyncio.run(_ws_check()):
                return 1
            print(f"[StartBeo] Browser candidate: {find_browser_executable() or 'default_browser'}")
            return 0

        if not args.no_browser:
            bproc = launch_browser(_BASE_URL)
            if bproc is not None:
                children.append(bproc)
            print(f"[StartBeo] BEO HUD opened at {_BASE_URL} (Ctrl+C or Tray Quit to stop)")

        if args.with_overlay:
            ov_script = str(_ROOT_DIR / "overlay" / "screen_overlay.py")
            ov_proc = subprocess.Popen([resolve_venv_python(), ov_script, f"ws://{_HOST}:{_PORT}/ws"], cwd=str(_ROOT_DIR))
            children.append(ov_proc)
            print("[StartBeo] PyQt6 transparent overlay active (Ctrl+Alt+C for Circle-to-Ask)")

        if not args.no_tray:
            try:
                tray = build_tray_controller(_BASE_URL, children=children)
                tray["icon"].run()
                return 0
            except Exception as exc:
                print(f"[StartBeo] Tray unavailable ({exc}), falling back to foreground wait.")

        server_owned = children[0] if children and children[0].args and "hud_server.py" in str(children[0].args) else None
        if server_owned is not None:
            while server_owned.poll() is None:
                time.sleep(0.4)
        return 0
    finally:
        cleanup_children(children)


if __name__ == "__main__":
    raise SystemExit(main())
