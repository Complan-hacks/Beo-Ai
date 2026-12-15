"""
Atticus-Style Transparent Click-Through Desktop Screen Overlay for Windows (Prompt 7).

Provides:
1. Transparent always-on-top PyQt6 full-screen click-through overlay
   (`WindowTransparentForInput` on by default; toggled via `set_ignore_cursor_events(bool)`).
2. Circle-to-Ask (`Ctrl+Alt+C`): captures full desktop via `mss`, pauses click-through so
   the user can drag a glowing neon-crimson (#FF1E56) lasso/box around any region,
   prompts for a quick question, sends cropped region + full context to Vision LLM,
   spawns a `GlanceCard` on the HUD, and speaks a 1-sentence summary.
3. Visual "Teach & Draw" Step-by-Step Pointer:
   For queries like "Where do I click to [goal]?", resolves target coordinates via
   Windows UIA bounding rectangles (primary) or Vision LLM `[ymin, xmin, ymax, xmax]`
   fallback, then draws a pulsing neon-crimson ring + arrow + step instruction directly
   over the real Windows UI control while remaining 100% click-through.
"""

from __future__ import annotations

import io
import json
import os
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple


def scale_normalized_box_to_screen(box_2d: List[float], screen_w: int, screen_h: int) -> List[int]:
    """Scale normalized `[ymin, xmin, ymax, xmax]` (0..1000) coordinates to screen `[x, y, w, h]` pixels."""
    if not box_2d or len(box_2d) < 4:
        return [0, 0, 40, 40]
    ymin, xmin, ymax, xmax = [float(v) for v in box_2d[:4]]
    x = int(max(0, min(screen_w - 8, (xmin / 1000.0) * screen_w)))
    y = int(max(0, min(screen_h - 8, (ymin / 1000.0) * screen_h)))
    w = max(24, int(((xmax - xmin) / 1000.0) * screen_w))
    h = max(24, int(((ymax - ymin) / 1000.0) * screen_h))
    return [x, y, w, h]


def capture_screen_png(region: Optional[Tuple[int, int, int, int]] = None) -> Tuple[bytes, Tuple[int, int]]:
    """Capture primary virtual screen (or crop `(left, top, width, height)`) via `mss`."""
    import mss
    from PIL import Image

    with mss.mss() as sct:
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        if region:
            l, t, w, h = [int(v) for v in region]
            grab_box = {"left": max(mon["left"], l), "top": max(mon["top"], t), "width": max(16, w), "height": max(16, h)}
        else:
            grab_box = mon
        shot = sct.grab(grab_box)
        img = Image.frombytes("RGB", shot.size, shot.rgb)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue(), shot.size


def find_uia_target_bounds(goal: str) -> Optional[Dict[str, Any]]:
    """
    Search foreground window Windows UIA elements matching keywords in `goal`.
    Returns `{name, rect: [left, top, width, height]}` or None.
    """
    keywords = [w for w in re.findall(r"[a-zA-Z0-9]{2,}", (goal or "").lower()) if w not in ("where", "click", "how", "the", "to", "do", "i", "button", "open", "settings")]
    if not keywords:
        return None
    try:
        import uiautomation as auto  # type: ignore

        fg = auto.GetForegroundControl()
        if not fg:
            return None

        best: Optional[Tuple[int, Dict[str, Any]]] = None
        visited = 0
        for ctrl, _depth in auto.WalkControl(fg, includeTop=False, maxDepth=7):
            visited += 1
            if visited > 220:
                break
            name = (getattr(ctrl, "Name", "") or "").strip()
            if not name:
                continue
            nl = name.lower()
            hits = sum(1 for kw in keywords if kw in nl)
            if hits <= 0:
                continue
            rect = getattr(ctrl, "BoundingRectangle", None)
            if not rect:
                continue
            w = max(0, int(rect.right - rect.left))
            h = max(0, int(rect.bottom - rect.top))
            if w < 6 or h < 6:
                continue
            cand = {"name": name, "rect": [int(rect.left), int(rect.top), w, h], "source": "uia"}
            if best is None or hits > best[0]:
                best = (hits, cand)
        return best[1] if best else None
    except Exception:
        return None


class OverlayController:
    """Thread-safe controller coordinating PyQt6 transparent overlay, Circle-to-Ask, and Teach pointers."""

    def __init__(self, vision_qa_fn: Optional[Callable[[bytes, str], str]] = None):
        self._lock = threading.RLock()
        self.ignore_cursor_events: bool = True
        self.mode: str = "idle"  # idle | lasso | teach
        self.pointer_steps: List[Dict[str, Any]] = []
        self.current_step_idx: int = 0
        self._vision_qa_fn = vision_qa_fn
        self._qt_widget = None  # optional PyQt6 widget reference

    def set_ignore_cursor_events(self, ignore: bool) -> None:
        with self._lock:
            self.ignore_cursor_events = bool(ignore)
            w = self._qt_widget
        if w is not None:
            try:
                w.apply_click_through(bool(ignore))
            except Exception:
                pass

    def build_circle_to_ask_payload(
        self,
        bbox: Tuple[int, int, int, int],
        question: str = "What is this?",
        screen_capture_fn: Optional[Callable[[Optional[Tuple[int, int, int, int]]], Tuple[bytes, Tuple[int, int]]]] = None,
    ) -> Dict[str, Any]:
        """Capture cropped region + downscaled full-screen context via `mss` as a `user_text_command` payload."""
        import base64
        from PIL import Image

        cap = screen_capture_fn or capture_screen_png
        crop_bytes, crop_size = cap(bbox)
        full_b64 = ""
        try:
            full_bytes, _ = cap(None)
            img = Image.open(io.BytesIO(full_bytes))
            img.thumbnail((640, 360))
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            full_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            full_b64 = ""

        return {
            "type": "user_text_command",
            "source": "circle_to_ask",
            "text": question,
            "image_b64": base64.b64encode(crop_bytes).decode("ascii"),
            "full_context_b64": full_b64,
            "crop_box": list(bbox),
            "crop_size": list(crop_size),
        }

    def analyze_circle_payload(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Run Vision analysis on a `user_text_command` (`source='circle_to_ask'`), open GlanceCard, speak summary."""
        import base64

        question = str(payload.get("text") or "What is this and how can I fix or use it?")
        bbox = tuple(payload.get("crop_box") or (0, 0, 320, 180))
        crop_size = tuple(payload.get("crop_size") or (bbox[2], bbox[3]))
        crop_b64 = str(payload.get("image_b64") or "")
        crop_bytes = base64.b64decode(crop_b64) if crop_b64 else b""

        answer = ""
        if self._vision_qa_fn is not None:
            answer = self._vision_qa_fn(crop_bytes, question)
        else:
            try:
                from Brain.router import get_model_router
                res = get_model_router().chat(
                    [
                        {
                            "role": "system",
                            "content": "You are Beo inspecting a cropped screen region on Windows. Be sharp, concise, and actionable.",
                        },
                        {"role": "user", "content": question},
                    ],
                    task_type="vision",
                    tier="strong",
                    image_bytes=crop_bytes,
                    image_mime="image/png",
                    max_tokens=450,
                )
                answer = (res.content or "").strip() or (res.error or "")
            except Exception as exc:
                answer = f"Vision analysis unavailable: {exc}"

        if not answer:
            answer = f"Captured region ({crop_size[0]}x{crop_size[1]}px). No Vision provider responded."

        self.set_ignore_cursor_events(True)
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().upsert_card(
                card_type="glance",
                card_id="circle_to_ask",
                title="CIRCLE // ANALYSIS",
                payload={
                    "header": f"Region ({crop_size[0]}x{crop_size[1]}px)",
                    "subtitle": question[:80],
                    "badge_row": [{"label": "CIRCLE-TO-ASK", "tone": "crimson"}],
                    "bullet_list": [line.strip("-• ") for line in answer.splitlines() if line.strip()][:6],
                },
            )
            get_hud_bus().set_ticker(f"[Circle-to-Ask] {answer[:72]}")
        except Exception:
            pass

        spoken_summary = answer.split(".")[0].strip() + "." if "." in answer else answer[:160]
        try:
            from Brain.persona import strip_for_speech
            spoken_summary = strip_for_speech(spoken_summary)
        except Exception:
            pass

        return {
            "status": "success",
            "intent": "CIRCLE_TO_ASK",
            "region": list(bbox),
            "answer": answer,
            "user_text_command": {k: v for k, v in payload.items() if k != "image_b64"},
            "response": spoken_summary,
        }

    def circle_to_ask(
        self,
        bbox: Tuple[int, int, int, int],
        question: str = "What is this and how can I fix or use it?",
        screen_capture_fn: Optional[Callable[[Optional[Tuple[int, int, int, int]]], Tuple[bytes, Tuple[int, int]]]] = None,
    ) -> Dict[str, Any]:
        """Crop screen region via `mss`, package `user_text_command`, analyze with Vision LLM, spawn GlanceCard."""
        payload = self.build_circle_to_ask_payload(bbox, question=question, screen_capture_fn=screen_capture_fn)
        return self.analyze_circle_payload(payload)

    def teach_and_draw(
        self,
        goal: str,
        uia_finder: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
        screen_capture_fn: Optional[Callable[[Optional[Tuple[int, int, int, int]]], Tuple[bytes, Tuple[int, int]]]] = None,
    ) -> Dict[str, Any]:
        """
        Inspect UIA bounds + Vision LLM fallback to compute click pointer coordinates for `goal`.
        Overlay stays click-through while pulsing indicator highlights target.
        """
        steps: List[Dict[str, Any]] = []
        uia_hit = (uia_finder or find_uia_target_bounds)(goal)
        if uia_hit:
            steps.append(
                {
                    "step": 1,
                    "rect": uia_hit["rect"],
                    "instruction": f"Click '{uia_hit['name']}'",
                    "source": "uia",
                }
            )
        else:
            # Vision coordinate fallback
            try:
                cap = screen_capture_fn or capture_screen_png
                full_png, (sw, sh) = cap(None)
                if self._vision_qa_fn is not None:
                    raw = self._vision_qa_fn(full_png, f"Where do I click to: {goal}? Return JSON steps [{{ymin, xmin, ymax, xmax, instruction}}].")
                else:
                    from Brain.router import get_model_router
                    res = get_model_router().chat(
                        [
                            {
                                "role": "user",
                                "content": f"Where should the user click on this Windows desktop to '{goal}'? Return JSON: {{\"steps\": [{{\"ymin\": int, \"xmin\": int, \"ymax\": int, \"xmax\": int, \"instruction\": str}}]}} (0..1000 scale).",
                            }
                        ],
                        task_type="vision",
                        tier="strong",
                        json_mode=True,
                        image_bytes=full_png,
                        image_mime="image/png",
                        max_tokens=400,
                    )
                    raw = res.content or ""
                m = re.search(r"(\{.*\}|\[.*\])", raw, re.S)
                if m:
                    parsed = json.loads(m.group(0))
                    raw_steps = parsed.get("steps", []) if isinstance(parsed, dict) else parsed
                    for idx, st in enumerate(raw_steps or [], 1):
                        if not isinstance(st, dict):
                            continue
                        rect = scale_normalized_box_to_screen(
                            [st.get("ymin", 450), st.get("xmin", 450), st.get("ymax", 550), st.get("xmax", 550)],
                            sw,
                            sh,
                        )
                        steps.append(
                            {
                                "step": idx,
                                "rect": rect,
                                "instruction": str(st.get("instruction") or goal),
                                "source": "vision",
                            }
                        )
            except Exception:
                pass

        with self._lock:
            self.ignore_cursor_events = True
            self.mode = "teach" if steps else "idle"
            self.pointer_steps = steps
            self.current_step_idx = 0
            w = self._qt_widget
        if w is not None:
            try:
                w.apply_click_through(True)
                w.set_teach_step(steps[0] if steps else None)
            except Exception:
                pass

        try:
            from Brain.hud_events import get_hud_bus
            if steps:
                get_hud_bus().publish({"type": "screen_overlay", "mode": "pointer", "action": "pointer", "step": steps[0], "steps": steps})
                get_hud_bus().set_ticker(f"[Teach] Step 1/{len(steps)}: {steps[0]['instruction']}")
                get_hud_bus().upsert_card(
                    card_type="glance",
                    card_id="teach_pointer",
                    title="TEACH // POINTER",
                    payload={
                        "header": f"Teach: {goal[:48]}",
                        "subtitle": "Click target or say 'Next'",
                        "bullet_list": [f"Step {s['step']}: {s['instruction']}" for s in steps],
                    },
                )
                self._start_teach_click_watcher()
        except Exception:
            pass

        if not steps:
            return {"status": "not_found", "intent": "TEACH_POINTER", "steps": [], "response": "Could not locate that control on screen."}
        return {
            "status": "success",
            "intent": "TEACH_POINTER",
            "steps": steps,
            "current_step": steps[0],
            "response": steps[0]["instruction"],
        }

    def _start_teach_click_watcher(self) -> None:
        """Auto-advance teach steps when the user clicks the real highlighted Windows UI element."""
        if os.name != "nt":
            return

        def _watch():
            import ctypes
            user32 = ctypes.windll.user32
            VK_LBUTTON = 0x01
            was_down = bool(user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
            time.sleep(0.35)
            while self.mode == "teach":
                down = bool(user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
                if down and not was_down:
                    time.sleep(0.18)
                    self.next_step()
                    time.sleep(0.3)
                was_down = down
                time.sleep(0.05)

        threading.Thread(target=_watch, daemon=True, name="beo-teach-click-watch").start()

    def clear_overlay(self) -> Dict[str, Any]:
        with self._lock:
            self.mode = "idle"
            self.pointer_steps = []
            self.current_step_idx = 0
            self.ignore_cursor_events = True
            if self._qt_widget is not None:
                try:
                    self._qt_widget.set_teach_step(None)
                    self._qt_widget.set_bbox_list([])
                    self._qt_widget.apply_click_through(True)
                except Exception:
                    pass
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().publish({"type": "screen_overlay", "mode": "clear", "action": "clear"})
        except Exception:
            pass
        return {"status": "cleared"}

    def show_bboxes(self, boxes: List[Dict[str, Any]]) -> Dict[str, Any]:
        with self._lock:
            if self._qt_widget is not None:
                try:
                    self._qt_widget.set_bbox_list(list(boxes or []))
                except Exception:
                    pass
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().publish({"type": "screen_overlay", "mode": "bbox_list", "action": "bbox_list", "boxes": list(boxes or [])})
        except Exception:
            pass
        return {"status": "ok", "count": len(boxes or [])}

    def trigger_circle_lasso(self) -> Dict[str, Any]:
        """Trigger Circle-to-Ask capture (`Ctrl+Alt+C`): uses PyQt6 lasso if attached, else captures screen crop."""
        if self._qt_widget is not None:
            try:
                self._qt_widget.begin_lasso_capture()
                return {"status": "lasso_armed", "mode": "gui"}
            except Exception:
                pass
        return self.circle_to_ask((0, 0, 960, 540), "What is shown in this screen capture?")

    def next_step(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if not self.pointer_steps or self.current_step_idx + 1 >= len(self.pointer_steps):
                self.mode = "idle"
                self.pointer_steps = []
                self.current_step_idx = 0
                if self._qt_widget is not None:
                    self._qt_widget.set_teach_step(None)
                try:
                    from Brain.hud_events import get_hud_bus
                    get_hud_bus().publish({"type": "screen_overlay", "mode": "clear", "action": "clear"})
                except Exception:
                    pass
                return None
            self.current_step_idx += 1
            step = self.pointer_steps[self.current_step_idx]
            if self._qt_widget is not None:
                self._qt_widget.set_teach_step(step)
            try:
                from Brain.hud_events import get_hud_bus
                get_hud_bus().publish({"type": "screen_overlay", "mode": "pointer", "action": "pointer", "step": step, "steps": list(self.pointer_steps)})
            except Exception:
                pass
            return step


def _try_build_pyqt_overlay(controller: OverlayController):
    """Build transparent always-on-top PyQt6 overlay window (safe if imported headless)."""
    from PyQt6.QtCore import Qt, QRect, QTimer
    from PyQt6.QtGui import QColor, QPainter, QPen, QFont
    from PyQt6.QtWidgets import QApplication, QLineEdit, QWidget

    class TransparentScreenOverlay(QWidget):
        def __init__(self, ctrl: OverlayController):
            super().__init__()
            self.ctrl = ctrl
            self._teach_step: Optional[Dict[str, Any]] = None
            self._bbox_list: List[Dict[str, Any]] = []
            self._lasso_start = None
            self._lasso_end = None
            self._pending_bbox: Optional[Tuple[int, int, int, int]] = None
            self._pulse_phase = 0.0

            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
                | Qt.WindowType.WindowTransparentForInput
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
            screen = QApplication.primaryScreen()
            if screen:
                self.setGeometry(screen.geometry())

            # Compact floating Circle-to-Ask prompt input (hidden until lasso release)
            self._query_input = QLineEdit(self)
            self._query_input.setPlaceholderText("Ask about selection (e.g. 'What is this?', 'Fix this error')...")
            self._query_input.setStyleSheet(
                "background: rgba(10, 10, 12, 0.94); color: #F4F4F5; "
                "border: 1.5px solid #FF1E56; border-radius: 3px; padding: 6px 10px; "
                "font-family: Consolas, monospace; font-size: 11px;"
            )
            self._query_input.hide()
            self._query_input.returnPressed.connect(self._submit_circle_query)

            self._timer = QTimer(self)
            self._timer.timeout.connect(self._tick)
            self._timer.start(40)

        def _submit_circle_query(self):
            q = (self._query_input.text() or "").strip() or "What is this and how can I fix or use it?"
            bbox = self._pending_bbox or (0, 0, 640, 360)
            self._pending_bbox = None
            self._query_input.clear()
            self._query_input.hide()
            self.apply_click_through(True)
            threading.Thread(target=self.ctrl.circle_to_ask, args=(bbox, q), daemon=True).start()

        def _tick(self):
            self._pulse_phase = (self._pulse_phase + 0.14) % 6.283
            if self._teach_step or self._lasso_start or self._bbox_list:
                self.update()

        def apply_click_through(self, ignore: bool):
            self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, bool(ignore))
            self.show()

        def set_teach_step(self, step: Optional[Dict[str, Any]]):
            self._teach_step = step
            self.update()

        def set_bbox_list(self, boxes: List[Dict[str, Any]]):
            self._bbox_list = list(boxes or [])
            self.update()

        def begin_lasso_capture(self):
            self._lasso_start = None
            self._lasso_end = None
            self._query_input.hide()
            self.apply_click_through(False)
            self.activateWindow()

        def mousePressEvent(self, event):
            if not self.ctrl.ignore_cursor_events:
                self._lasso_start = event.pos()
                self._lasso_end = event.pos()
                self.update()

        def mouseMoveEvent(self, event):
            if self._lasso_start is not None:
                self._lasso_end = event.pos()
                self.update()

        def mouseReleaseEvent(self, event):
            if self._lasso_start is not None and self._lasso_end is not None:
                x1, y1 = self._lasso_start.x(), self._lasso_start.y()
                x2, y2 = self._lasso_end.x(), self._lasso_end.y()
                self._lasso_start = None
                self._lasso_end = None
                bx, by = min(x1, x2), min(y1, y2)
                bw, bh = max(24, abs(x2 - x1)), max(24, abs(y2 - y1))
                self._pending_bbox = (bx, by, bw, bh)
                self._query_input.setGeometry(bx, min(self.height() - 46, by + bh + 8), min(420, max(280, bw)), 34)
                self._query_input.show()
                self._query_input.setFocus()
                self.update()

        def paintEvent(self, event):
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            crimson = QColor(255, 30, 86, 235)
            fill_crimson = QColor(255, 30, 86, 36)
            mono_font = QFont("Consolas", 10, QFont.Weight.Bold)
            painter.setFont(mono_font)

            if self._lasso_start is not None and self._lasso_end is not None:
                rect = QRect(self._lasso_start, self._lasso_end).normalized()
                painter.setPen(QPen(crimson, 2.0))
                painter.setBrush(fill_crimson)
                painter.drawRoundedRect(rect, 4, 4)

            for b in self._bbox_list:
                r = b.get("rect")
                if not r or len(r) < 4:
                    continue
                bx, by, bw, bh = [int(v) for v in r[:4]]
                painter.setPen(QPen(crimson, 1.5))
                painter.setBrush(fill_crimson)
                painter.drawRect(bx, by, bw, bh)
                lbl = str(b.get("label") or "").upper()
                if lbl:
                    painter.fillRect(bx, max(0, by - 16), min(200, len(lbl) * 8 + 12), 16, crimson)
                    painter.setPen(QColor(255, 255, 255))
                    painter.drawText(bx + 5, max(12, by - 4), lbl)

            if self._teach_step:
                l, t, w, h = self._teach_step["rect"]
                pad = int(6 + 4 * abs(math.sin(self._pulse_phase))) if "math" in globals() else 6
                painter.setPen(QPen(crimson, 2.5))
                painter.setBrush(fill_crimson)
                painter.drawEllipse(l - pad, t - pad, w + pad * 2, h + pad * 2)
                # Directional pointer line + crisp uppercase instruction tag
                cx, cy = l + w // 2, max(24, t - pad)
                painter.drawLine(max(12, cx - 26), max(12, cy - 26), cx, cy)
                tag = f"STEP {self._teach_step['step']} // {str(self._teach_step['instruction']).upper()}"
                tag_w = min(460, len(tag) * 7 + 16)
                tag_y = max(4, t - pad - 24)
                painter.fillRect(max(4, l), tag_y, tag_w, 18, crimson)
                painter.setPen(QColor(255, 255, 255))
                painter.drawText(max(10, l + 6), tag_y + 13, tag)

    import math  # ensure math is available in module scope
    globals()["math"] = math
    return TransparentScreenOverlay(controller)


_overlay_controller: Optional[OverlayController] = None
_overlay_lock = threading.Lock()


def get_overlay_controller() -> OverlayController:
    global _overlay_controller
    with _overlay_lock:
        if _overlay_controller is None:
            _overlay_controller = OverlayController()
        return _overlay_controller
