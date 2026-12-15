"""
Thread-safe Real-Time HUD Event Bus & Declarative Card Registry for BEO.

Bridges synchronous backend modules (IntentRouter, Outbox, TTS, Scheduler, Agents)
with the FastAPI + WebSocket Spatial HUD (`hud_server.py`) and React Three.js UI.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple


VALID_ORB_STATES = {
    "idle",
    "listening",
    "thinking",
    "confirming",
    "executing",
    "speaking",
    "error",
}


def normalize_hud_state(state: str) -> str:
    s = (state or "idle").strip().lower()
    if s in ("working", "processing"):
        return "executing"
    return s if s in VALID_ORB_STATES else "idle"


class HUDEventBus:
    """Thread-safe HUD state, workspace cards, and async WS pub/sub."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._subscribers: List[Tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []
        self._cards: Dict[str, Dict[str, Any]] = {}
        self._state: Dict[str, Any] = {
            "state": "idle",
            "audio_level": 0.0,
            "subtitle": "",
            "ticker": "BEO CORE ONLINE · READY",
            "model_slot": "Slot 1 · Cloud · Gemini",
            "active_slot": "cloud",
            "mic_active": False,
            "backend_mic_active": False,
            "camera_live": False,
            "meeting_active": False,
            "active_tasks": 0,
            "mute_sfx": False,
        }

    # ── WebSocket Subscription ───────────────────────────────────────────

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=256)
        with self._lock:
            self._subscribers.append((loop, q))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers = [(lp, sq) for (lp, sq) in self._subscribers if sq is not q]

    def publish(self, event: Dict[str, Any]) -> None:
        payload = {"ts": time.time(), **event}
        with self._lock:
            subs = list(self._subscribers)
        for loop, q in subs:
            try:
                if loop.is_closed():
                    continue
                loop.call_soon_threadsafe(self._safe_put, q, payload)
            except Exception:
                pass

    @staticmethod
    def _safe_put(q: asyncio.Queue, item: Dict[str, Any]) -> None:
        try:
            if q.full():
                try:
                    q.get_nowait()
                except Exception:
                    pass
            q.put_nowait(item)
        except Exception:
            pass

    # ── HUD State Updates ────────────────────────────────────────────────

    def get_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "type": "snapshot",
                "hud": dict(self._state),
                "cards": list(self._cards.values()),
            }

    def set_state(self, state: str, subtitle: Optional[str] = None) -> None:
        norm = normalize_hud_state(state)
        with self._lock:
            self._state["state"] = norm
            if subtitle is not None:
                self._state["subtitle"] = str(subtitle)[:240]
            snap = dict(self._state)
        self.publish({"type": "state_update", "hud": snap})

    def update_hud(self, **fields: Any) -> None:
        with self._lock:
            for k, v in fields.items():
                if k == "state":
                    self._state[k] = normalize_hud_state(str(v))
                elif k in self._state:
                    self._state[k] = v
            snap = dict(self._state)
        self.publish({"type": "state_update", "hud": snap})

    def set_audio_level(self, level: float) -> None:
        clamped = max(0.0, min(1.0, float(level)))
        with self._lock:
            self._state["audio_level"] = clamped
            st = self._state["state"]
            mic = bool(self._state["mic_active"])
            bmic = bool(self._state["backend_mic_active"])
        self.publish({
            "type": "orb_state",
            "state": st,
            "audio_level": clamped,
            "mic_active": mic,
            "backend_mic_active": bmic,
        })

    def set_subtitle(self, text: str) -> None:
        clean = str(text or "")[:240]
        with self._lock:
            self._state["subtitle"] = clean
        self.publish({"type": "subtitle", "subtitle": clean})

    def set_ticker(self, text: str) -> None:
        clean = str(text or "")[:180]
        with self._lock:
            self._state["ticker"] = clean
        self.publish({"type": "ticker", "ticker": clean})

    def emit_sfx(self, cue: str) -> None:
        self.publish({"type": "sfx", "cue": str(cue)})

    # ── Declarative Workspace Cards (Glance / Confirmation / WebGL3D) ──────

    def upsert_card(
        self,
        card_type: str,
        title: str,
        payload: Dict[str, Any],
        card_id: Optional[str] = None,
        minimized: bool = False,
    ) -> Dict[str, Any]:
        cid = card_id or f"{card_type}_{uuid.uuid4().hex[:8]}"
        card = {
            "id": cid,
            "card_type": card_type,
            "title": str(title),
            "minimized": bool(minimized),
            "payload": dict(payload or {}),
            "updated_at": time.time(),
        }
        with self._lock:
            self._cards[cid] = card
        self.publish({"type": "card_upsert", "card": card})
        return card

    def set_card_minimized(self, card_id: str, minimized: bool) -> Optional[Dict[str, Any]]:
        with self._lock:
            card = self._cards.get(card_id)
            if not card:
                return None
            card["minimized"] = bool(minimized)
            card["updated_at"] = time.time()
            copy = dict(card)
        self.publish({"type": "card_upsert", "card": copy})
        return copy

    def remove_card(self, card_id: str) -> bool:
        with self._lock:
            existed = card_id in self._cards
            self._cards.pop(card_id, None)
        if existed:
            self.publish({"type": "card_remove", "card_id": card_id})
        return existed

    def list_cards(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._cards.values())

    def clear_cards(self) -> None:
        with self._lock:
            ids = list(self._cards.keys())
            self._cards.clear()
        for cid in ids:
            self.publish({"type": "card_remove", "card_id": cid})


_hud_bus: Optional[HUDEventBus] = None
_bus_lock = threading.Lock()


def get_hud_bus() -> HUDEventBus:
    global _hud_bus
    with _bus_lock:
        if _hud_bus is None:
            _hud_bus = HUDEventBus()
        return _hud_bus
