r"""
Windows System Tray Icon (`pystray`) & Clean Teardown + Single-Command Dev Runner for Beo (Prompt 11).

Run cleanly with:
    .\.venv\Scripts\python.exe UI\tray_runner.py
"""

from __future__ import annotations

import os
import sys
import threading
import webbrowser
from pathlib import Path

_ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT_DIR))


def build_beo_tray_image():
    """Generate minimalist Neon-Crimson + Obsidian BEO icon via Pillow (zero external assets)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (5, 5, 5, 255))
    draw = ImageDraw.Draw(img)
    draw.ellipse((6, 6, 58, 58), outline=(255, 30, 86, 255), width=4)
    draw.ellipse((18, 18, 46, 46), fill=(255, 30, 86, 230))
    draw.ellipse((26, 26, 38, 38), fill=(5, 5, 5, 255))
    return img


def shutdown_all_children() -> None:
    """Cleanly tear down all background threads, ConPTY processes, watchers, hotkeys, and copilot."""
    for mod_path, fn_call in (
        ("Brain.conpty_agent", lambda m: m.get_conpty_manager().kill_all()),
        ("Brain.watchers", lambda m: m.get_watch_engine().close()),
        ("Brain.live_awareness", lambda m: (m.get_awareness_loop().stop(), m.get_meeting_copilot().stop())),
        ("Brain.scheduler", lambda m: m.get_scheduler().stop()),
    ):
        try:
            mod = __import__(mod_path, fromlist=["*"])
            fn_call(mod)
        except Exception:
            pass
    try:
        import SpeechToText.voice_pipeline as vp
        if vp._global_hotkeys is not None:
            vp._global_hotkeys.stop()
    except Exception:
        pass


class BeoTrayApp:
    """Windows System Tray wrapper controlling HUD visibility, Wake Word, Copilot, and Clean Quit."""

    def __init__(self, hud_url: str = "http://127.0.0.1:8000"):
        self.hud_url = hud_url
        self.wake_enabled = True
        self._icon = None

    def show_hud(self, *_args):
        try:
            from hud_server import launch_hud_app_window
            if not launch_hud_app_window(self.hud_url):
                webbrowser.open(self.hud_url)
        except Exception:
            webbrowser.open(self.hud_url)

    def toggle_wake(self, *_args):
        self.wake_enabled = not self.wake_enabled
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().update_hud(mic_active=self.wake_enabled)
            get_hud_bus().set_ticker(f"[Tray] Wake word {'armed' if self.wake_enabled else 'muted'}")
        except Exception:
            pass

    def toggle_copilot(self, *_args):
        try:
            from Brain.live_awareness import get_meeting_copilot
            mc = get_meeting_copilot()
            if mc.active:
                mc.stop()
            else:
                mc.start()
        except Exception:
            pass

    def open_telemetry(self, *_args):
        try:
            from Brain.live_awareness import open_telemetry_card
            open_telemetry_card()
        except Exception:
            pass

    def quit_app(self, icon=None, *_args):
        shutdown_all_children()
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        os._exit(0)

    def run(self) -> None:
        import pystray
        menu = pystray.Menu(
            pystray.MenuItem("Open Beo HUD", self.show_hud, default=True),
            pystray.MenuItem("Toggle Wake Word", self.toggle_wake),
            pystray.MenuItem("Toggle Meeting Copilot", self.toggle_copilot),
            pystray.MenuItem("Open Telemetry", self.open_telemetry),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", self.quit_app),
        )
        self._icon = pystray.Icon("BeoAssistant", build_beo_tray_image(), "BEO Spatial Assistant", menu)
        self._icon.run()


def main():
    port = int(os.getenv("BEO_HUD_PORT", "8000"))
    url = f"http://127.0.0.1:{port}"
    try:
        from Beo import start_beo_threads
        start_beo_threads()
    except Exception as exc:
        print(f"[Runner] Beo threads error: {exc}")

    try:
        from hud_server import start_hud_server_thread
        start_hud_server_thread(host="127.0.0.1", port=port, open_window=True)
    except Exception as exc:
        print(f"[Runner] HUD server error: {exc}")

    print(f"[BEO] System Tray ready ({url})")
    BeoTrayApp(hud_url=url).run()


if __name__ == "__main__":
    main()
