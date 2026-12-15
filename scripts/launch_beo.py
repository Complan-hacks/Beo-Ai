r"""
One-Command BEO Windows System Tray Launcher (Prompt C3).

Checks local Ollama health, launches `hud_server.py` (with PyQt6 screen overlay),
starts background awareness/voice threads, opens the frameless `--app=http://127.0.0.1:8000`
HUD window, runs the `pystray` icon (`Open Beo HUD`, `Toggle Wake Word`,
`Toggle Meeting Copilot`, `Quit`), and cleanly tears down all child ConPTY/MCP/overlay
processes on exit.

Usage:
    .\.venv\Scripts\python.exe scripts\launch_beo.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import List

_ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT_DIR))

_CHILD_PROCS: List[subprocess.Popen] = []


def check_ollama_health() -> List[str]:
    """Return installed local Ollama models (empty list if offline/unreachable)."""
    try:
        from Brain.router import ModelRouter
        models = ModelRouter.auto_detect_ollama_models(force_refresh=True)
        print(f"[Launch] Ollama health: {len(models)} model(s) ready {models[:3]}")
        return models
    except Exception as exc:
        print(f"[Launch] Ollama check skipped: {exc}")
        return []


def terminate_child_processes() -> None:
    from UI.tray_runner import shutdown_all_children
    shutdown_all_children()
    for p in _CHILD_PROCS:
        try:
            if p.poll() is None:
                p.terminate()
        except Exception:
            pass


def main() -> None:
    port = int(os.getenv("BEO_HUD_PORT", "8000"))
    url = f"http://127.0.0.1:{port}"

    check_ollama_health()

    try:
        from Beo import start_beo_threads
        start_beo_threads()
    except Exception as exc:
        print(f"[Launch] Beo core threads note: {exc}")

    try:
        from hud_server import start_hud_server_thread
        start_hud_server_thread(host="127.0.0.1", port=port, open_window=True)
        print(f"[Launch] Spatial HUD listening at {url}")
    except Exception as exc:
        print(f"[Launch] HUD server error: {exc}")

    overlay_script = _ROOT_DIR / "overlay" / "screen_overlay.py"
    if os.getenv("BEO_OVERLAY_ENABLED", "1").strip().lower() in ("1", "true", "yes") and overlay_script.exists():
        try:
            p = subprocess.Popen([sys.executable, str(overlay_script), f"ws://127.0.0.1:{port}/ws"])
            _CHILD_PROCS.append(p)
        except Exception as exc:
            print(f"[Launch] Overlay process skipped: {exc}")

    from UI.tray_runner import BeoTrayApp

    tray = BeoTrayApp(hud_url=url)
    orig_quit = tray.quit_app

    def _clean_quit(icon=None, *_args):
        terminate_child_processes()
        orig_quit(icon)

    tray.quit_app = _clean_quit  # type: ignore[method-assign]
    tray.run()


if __name__ == "__main__":
    main()
