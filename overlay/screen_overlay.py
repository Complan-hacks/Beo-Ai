"""
Standalone / HUD-Connected PyQt6 Transparent Click-Through Desktop Overlay (Prompt C1).

Connects to `hud_server.py` `/ws` (`ws://127.0.0.1:8000/ws`) listening for
`screen_overlay` events (`mode`: `"clear"` | `"pointer"` | `"bbox_list"`),
and re-exports `OverlayController`, `get_overlay_controller`, `capture_screen_png`,
`scale_normalized_box_to_screen`, and `find_uia_target_bounds`.
"""

from __future__ import annotations

import json
import sys
import threading

from UI.screen_overlay import (
    OverlayController,
    _try_build_pyqt_overlay,
    capture_screen_png,
    find_uia_target_bounds,
    get_overlay_controller,
    scale_normalized_box_to_screen,
)


def run_ws_overlay(ws_url: str = "ws://127.0.0.1:8000/ws") -> None:
    """Launch PyQt6 transparent overlay synchronized with `hud_server.py` WebSocket events."""
    from PyQt6.QtWidgets import QApplication
    import websockets
    import asyncio

    app = QApplication.instance() or QApplication(sys.argv)
    ctrl = get_overlay_controller()
    widget = _try_build_pyqt_overlay(ctrl)
    ctrl._qt_widget = widget
    widget.show()

    def _ws_listener():
        async def _listen():
            while True:
                try:
                    async with websockets.connect(ws_url) as ws:
                        async for raw in ws:
                            try:
                                ev = json.loads(raw)
                            except Exception:
                                continue
                            if ev.get("type") == "screen_overlay":
                                mode = ev.get("mode") or ev.get("action")
                                if mode == "clear":
                                    ctrl.clear_overlay()
                                elif mode == "pointer" and ev.get("step"):
                                    widget.set_teach_step(ev["step"])
                                elif mode == "bbox_list":
                                    widget.set_bbox_list(ev.get("boxes") or [])
                except Exception:
                    await asyncio.sleep(2.0)

        asyncio.run(_listen())

    threading.Thread(target=_ws_listener, daemon=True, name="beo-overlay-ws").start()
    app.exec()


__all__ = [
    "OverlayController",
    "get_overlay_controller",
    "capture_screen_png",
    "scale_normalized_box_to_screen",
    "find_uia_target_bounds",
    "run_ws_overlay",
]

if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else "ws://127.0.0.1:8000/ws"
    run_ws_overlay(url)
