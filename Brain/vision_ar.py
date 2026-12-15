"""
Live Camera Vision & Dynamic AR Bounding-Box Grounding Service for Beo (Prompt 6).

Manages session `active_targets` and normalized `[ymin, xmin, ymax, xmax, label]`
`tracked_boxes` (0..1000 scale). Supports:
- Natural target mutations: open/close camera, compound highlight lists,
  incremental add ("as well"/"also"), selective filter ("other than"/"only"),
  and clear highlights.
- Frame change delta hashing so stationary camera feeds don't spam Vision API calls.
- Gemini Vision primary structured JSON grounder, with local Ollama Vision / lightweight
  NumPy-edge heuristic fallback when offline.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple


def _split_target_list(raw: str) -> List[str]:
    cleaned = re.sub(r"\b(?:the|a|an|please|my)\b", " ", (raw or "").strip(), flags=re.I)
    parts = re.split(r"\s*(?:,|\band\b|\bplus\b)\s*", cleaned, flags=re.I)
    out: List[str] = []
    seen = set()
    for p in parts:
        tok = re.sub(r"\s+", " ", p).strip(" .!?'\"")
        if tok and tok.lower() not in seen:
            seen.add(tok.lower())
            out.append(tok)
    return out


class VisionARService:
    """Session manager for live camera AR targets, tracked bounding boxes, and grounding."""

    def __init__(self, vision_fn: Optional[Callable[[bytes, List[str]], List[Dict[str, Any]]]] = None):
        self._lock = threading.RLock()
        self.camera_open: bool = False
        self.active_targets: List[str] = []
        self.tracked_boxes: List[Dict[str, Any]] = []
        self._last_frame_hash: str = ""
        self._last_ground_ts: float = 0.0
        self._vision_fn = vision_fn

    def _sync_hud_card(self) -> None:
        try:
            from Brain.hud_events import get_hud_bus
            bus = get_hud_bus()
            bus.update_hud(camera_live=self.camera_open)
            if self.camera_open:
                bus.upsert_card(
                    card_type="camera_ar",
                    card_id="camera_ar_feed",
                    title="Camera AR Grounding",
                    payload={
                        "camera_live": True,
                        "targets": list(self.active_targets),
                        "boxes": list(self.tracked_boxes),
                    },
                )
            else:
                bus.remove_card("camera_ar_feed")
        except Exception:
            pass
        try:
            from Brain.context_graph import get_context_graph
            get_context_graph().register_vision_ar(
                list(self.active_targets),
                list(self.tracked_boxes),
                camera_live=self.camera_open,
            )
        except Exception:
            pass

    def handle_command(self, text: str) -> Optional[Dict[str, Any]]:
        """Parse and apply natural camera/AR target mutations. Returns None if not a camera/AR command."""
        raw = (text or "").strip()
        low = raw.lower()
        # Strip wake prefix and trailing punctuation cleanly
        low = re.sub(r"^(?:hey\s+)?(?:beo|buddha|jarvis|hello\s+beo)[,\s]+", "", low).strip()
        low = re.sub(r"[.?!]+$", "", low).strip()

        if re.match(r"^(?:open|start|show|turn on)(?:\s+the)?\s+(?:camera|webcam|cam|ar\s+camera)$", low):
            with self._lock:
                self.camera_open = True
                self._sync_hud_card()
            from Brain.persona import witty_camera_open_line
            return {
                "status": "success",
                "intent": "VISION_CAMERA_OPEN",
                "camera_live": True,
                "targets": list(self.active_targets),
                "response": witty_camera_open_line(),
            }

        if re.match(r"^(?:close|stop|hide|turn off)(?:\s+the)?\s+(?:camera|webcam|cam|ar\s+camera)$", low):
            with self._lock:
                self.camera_open = False
                self.active_targets = []
                self.tracked_boxes = []
                self._sync_hud_card()
            from Brain.persona import witty_camera_close_line
            return {
                "status": "success",
                "intent": "VISION_CAMERA_CLOSE",
                "camera_live": False,
                "response": witty_camera_close_line(),
            }

        if re.match(r"^(?:clear|remove|hide)(?:\s+all)?\s+(?:highlights|boxes|ar\s+boxes|targets)$", low):
            with self._lock:
                self.active_targets = []
                self.tracked_boxes = []
                self._sync_hud_card()
            return {
                "status": "success",
                "intent": "VISION_CLEAR_HIGHLIGHTS",
                "targets": [],
                "boxes": [],
                "response": "Cleared AR highlights.",
            }

        # Selective filter: "clear everything other than the notebook" / "keep only the coffee cup"
        m_only = re.match(
            r"^(?:clear|remove|hide)\s+(?:everything|all|highlights)\s+(?:other\s+than|except(?:\s+for)?)\s+(.+)$",
            low,
        ) or re.match(r"^(?:keep|show)\s+only\s+(.+)$", low)
        if m_only:
            kept = _split_target_list(m_only.group(1))
            kept_low = {k.lower() for k in kept}
            with self._lock:
                self.active_targets = [t for t in self.active_targets if t.lower() in kept_low] or kept
                self.tracked_boxes = [
                    b for b in self.tracked_boxes if str(b.get("label", "")).lower() in kept_low
                ]
                self._sync_hud_card()
                targets_copy = list(self.active_targets)
            return {
                "status": "success",
                "intent": "VISION_FILTER_TARGETS",
                "targets": targets_copy,
                "response": f"Keeping only: {', '.join(targets_copy)}.",
            }

        # Highlight / track objects (supports incremental "add ... as well" / "also ...")
        m_hi = re.match(
            r"^(?:also\s+)?(?:highlight|add|track|box|find|locate|point out)\s+(.+)$",
            low,
        )
        if m_hi:
            body = m_hi.group(1).strip()
            incremental = False
            if re.search(r"\b(?:as\s+well|too)\b", body) or low.startswith(("also ", "add ")):
                incremental = True
                body = re.sub(r"\b(?:as\s+well|too)\b", "", body).strip()
            new_targets = _split_target_list(body)
            if not new_targets:
                return None
            with self._lock:
                self.camera_open = True
                if incremental:
                    existing_low = {t.lower() for t in self.active_targets}
                    for nt in new_targets:
                        if nt.lower() not in existing_low:
                            self.active_targets.append(nt)
                            existing_low.add(nt.lower())
                else:
                    self.active_targets = new_targets
                self._last_frame_hash = ""  # trigger fresh grounding on next frame
                self._sync_hud_card()
                targets_copy = list(self.active_targets)
            from Brain.persona import witty_highlight_line
            return {
                "status": "success",
                "intent": "VISION_HIGHLIGHT",
                "camera_live": True,
                "incremental": incremental,
                "targets": targets_copy,
                "response": witty_highlight_line(targets_copy, incremental=incremental, added=new_targets),
            }

        return None

    @staticmethod
    def _parse_boxes_json(raw_text: str, targets: List[str]) -> List[Dict[str, Any]]:
        if not raw_text:
            return []
        m = re.search(r"(\{.*\}|\[.*\])", raw_text, re.S)
        if not m:
            return []
        try:
            parsed = json.loads(m.group(0))
        except Exception:
            return []
        items = parsed.get("boxes", parsed.get("objects", [])) if isinstance(parsed, dict) else parsed
        if not isinstance(items, list):
            return []
        boxes: List[Dict[str, Any]] = []
        for item in items:
            if isinstance(item, dict):
                ymin = int(max(0, min(1000, item.get("ymin", 0))))
                xmin = int(max(0, min(1000, item.get("xmin", 0))))
                ymax = int(max(0, min(1000, item.get("ymax", 0))))
                xmax = int(max(0, min(1000, item.get("xmax", 0))))
                lbl = str(item.get("label") or "").strip()
            elif isinstance(item, (list, tuple)) and len(item) >= 5:
                ymin, xmin, ymax, xmax, lbl = int(item[0]), int(item[1]), int(item[2]), int(item[3]), str(item[4])
            else:
                continue
            if ymax <= ymin or xmax <= xmin or not lbl:
                continue
            boxes.append(
                {
                    "ymin": max(0, min(1000, ymin)),
                    "xmin": max(0, min(1000, xmin)),
                    "ymax": max(0, min(1000, ymax)),
                    "xmax": max(0, min(1000, xmax)),
                    "label": lbl,
                    "box_2d": [ymin, xmin, ymax, xmax],
                }
            )
        return boxes

    def ground_frame(
        self,
        image_bytes: bytes,
        targets: Optional[List[str]] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Ground active targets on a frame. Skips LLM re-grounding when frame hash is unchanged.
        """
        with self._lock:
            tgt_list = list(targets if targets is not None else self.active_targets)
            if not tgt_list:
                self.tracked_boxes = []
                self._sync_hud_card()
                return {"status": "idle", "boxes": [], "targets": [], "skipped": True}

            frame_hash = hashlib.md5(image_bytes[:8192] + str(len(image_bytes)).encode()).hexdigest()
            if not force and frame_hash == self._last_frame_hash and self.tracked_boxes:
                return {"status": "cached", "boxes": list(self.tracked_boxes), "targets": tgt_list, "skipped": True}

        boxes: List[Dict[str, Any]] = []
        if self._vision_fn is not None:
            boxes = list(self._vision_fn(image_bytes, tgt_list) or [])
        else:
            # Primary Gemini Vision -> Ollama Vision fallback via ModelRouter
            try:
                from Brain.router import get_model_router
                prompt = (
                    f"Locate these objects in the image: {', '.join(tgt_list)}.\n"
                    "Return JSON only: {\"boxes\": [{\"ymin\": int, \"xmin\": int, \"ymax\": int, \"xmax\": int, \"label\": str}]} "
                    "using normalized 0..1000 coordinates."
                )
                res = get_model_router().chat(
                    [{"role": "user", "content": prompt}],
                    task_type="vision",
                    tier="strong",
                    json_mode=True,
                    image_bytes=image_bytes,
                    image_mime="image/jpeg",
                    max_tokens=500,
                )
                if not res.error and res.content:
                    boxes = self._parse_boxes_json(res.content, tgt_list)
            except Exception:
                boxes = []

        # Offline deterministic lightweight salient-region fallback if no vision model answered
        if not boxes and image_bytes:
            boxes = _offline_salient_boxes(image_bytes, tgt_list)

        with self._lock:
            self._last_frame_hash = frame_hash
            self._last_ground_ts = time.time()
            self.tracked_boxes = boxes
            self._sync_hud_card()
            if boxes:
                try:
                    from Brain.hud_events import get_hud_bus
                    get_hud_bus().emit_sfx("lock_on")
                except Exception:
                    pass
            return {"status": "success", "boxes": list(boxes), "targets": tgt_list, "skipped": False}

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "camera_live": self.camera_open,
                "targets": list(self.active_targets),
                "boxes": list(self.tracked_boxes),
                "last_ground_ts": self._last_ground_ts,
            }


def _offline_salient_boxes(image_bytes: bytes, targets: List[str]) -> List[Dict[str, Any]]:
    """Fast PIL luminance gradient detector fallback when offline with no vision LLM."""
    try:
        from PIL import Image
        import numpy as np

        img = Image.open(io.BytesIO(image_bytes)).convert("L").resize((120, 90))
        arr = np.asarray(img, dtype=np.float32)
        gx = np.abs(np.diff(arr, axis=1, prepend=arr[:, :1]))
        gy = np.abs(np.diff(arr, axis=0, prepend=arr[:1, :]))
        edge = gx + gy
        thresh = float(np.percentile(edge, 85))
        ys, xs = np.where(edge >= thresh)
        if ys.size < 4:
            return []
        ymin = int(max(40, (ys.min() / 90.0) * 1000))
        ymax = int(min(960, (ys.max() / 90.0) * 1000))
        xmin = int(max(40, (xs.min() / 120.0) * 1000))
        xmax = int(min(960, (xs.max() / 120.0) * 1000))
        return [{"ymin": ymin, "xmin": xmin, "ymax": ymax, "xmax": xmax, "label": targets[0], "box_2d": [ymin, xmin, ymax, xmax]}]
    except Exception:
        return []


_vision_ar: Optional[VisionARService] = None
_vision_lock = threading.Lock()


def get_vision_ar() -> VisionARService:
    global _vision_ar
    with _vision_lock:
        if _vision_ar is None:
            _vision_ar = VisionARService()
        return _vision_ar
