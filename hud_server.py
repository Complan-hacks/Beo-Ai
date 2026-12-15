r"""
BEO Rose AI Spatial HUD Server (FastAPI + WebSocket + SPA Host).

Bridges existing synchronous BEO Voice / IntentRouter / Outbox / Safety core
with the React + Three.js Spatial HUD (`frontend/dist`) and exposes REST/WS
controls for cards, edited confirmations, audio_level, and live state sync.

Run standalone:
    .\.venv\Scripts\python.exe hud_server.py --open
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from Brain.hud_events import get_hud_bus


_ROOT_DIR = Path(__file__).resolve().parent
_DIST_DIR = _ROOT_DIR / "frontend" / "dist"


app = FastAPI(title="BEO Spatial HUD API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_awareness_task: Optional[asyncio.Task] = None


def _should_autostart_voice() -> bool:
    if os.getenv("BEO_FORCE_BACKEND_MIC") == "1":
        return True
    if os.getenv("BEO_DISABLE_BACKEND_MIC") == "1":
        return False
    return "unittest" not in sys.modules


@app.on_event("startup")
async def _start_live_awareness_coroutine() -> None:
    global _awareness_task

    async def _loop():
        from Brain.live_context import get_awareness_loop
        al = get_awareness_loop()
        while True:
            try:
                await asyncio.to_thread(al.refresh_once)
            except Exception:
                pass
            await asyncio.sleep(8.0)

    _awareness_task = asyncio.create_task(_loop())

    if _should_autostart_voice():
        try:
            from TextToSpeech.Fast_DF_TTS import get_voice_profile_info
            vp = get_voice_profile_info()
            print(
                f"[TTS] Rose voice profile ready: kokoro={vp['kokoro']['voice']}@{vp['kokoro']['speed']} "
                f"(ready={vp['kokoro']['ready']}) -> edge={vp['edge_tts']['voice']} "
                f"({vp['edge_tts']['rate']}, {vp['edge_tts']['pitch']})"
            )
        except Exception:
            pass
        try:
            from SpeechToText.SpeechToText_python import start_hud_voice_listener
            start_hud_voice_listener(on_command=_execute_command_sync)
        except Exception as exc:
            print(f"[HUD] Voice listener autostart skipped: {exc}")
        try:
            from SpeechToText.voice_pipeline import start_voice_hotkeys
            start_voice_hotkeys(on_command=_execute_command_sync)
        except Exception as exc:
            print(f"[HUD] Global hotkeys autostart skipped: {exc}")
        try:
            from Brain.remote_bridge import get_remote_bridge
            started_br = get_remote_bridge().start()
            if started_br.get("telegram") or started_br.get("discord"):
                print(f"[RemoteBridge] Active: {started_br}")
        except Exception as exc:
            print(f"[RemoteBridge] Autostart skipped: {exc}")


@app.on_event("shutdown")
async def _stop_live_awareness_coroutine() -> None:
    global _awareness_task
    if _awareness_task is not None and not _awareness_task.done():
        _awareness_task.cancel()
        _awareness_task = None
    try:
        from SpeechToText.SpeechToText_python import get_hud_voice_listener
        get_hud_voice_listener().stop()
    except Exception:
        pass
    try:
        from SpeechToText.voice_pipeline import _global_hotkeys
        if _global_hotkeys is not None:
            _global_hotkeys.stop()
    except Exception:
        pass
    try:
        from Brain.remote_bridge import get_remote_bridge
        get_remote_bridge().stop()
    except Exception:
        pass


class CommandIn(BaseModel):
    text: str


class ConfirmIn(BaseModel):
    card_id: str
    approved: bool = False
    edited_args: Optional[Dict[str, Any]] = None


class MinimizeIn(BaseModel):
    minimized: bool = True


class CardCreateIn(BaseModel):
    card_type: str = "glance"
    title: str
    payload: Dict[str, Any] = {}
    card_id: Optional[str] = None
    minimized: bool = False


def _execute_command_sync(text: str) -> Dict[str, Any]:
    from Brain.intent_router import get_router
    from SpeechToText.speech_buffer import get_speech_buffer

    bus = get_hud_bus()
    buf = get_speech_buffer()
    bus.emit_sfx("endpoint")
    bus.set_state("thinking", subtitle=text)
    bus.set_ticker(f"CMD: {text[:80]}")

    try:
        if buf.is_stop_command(text):
            buf.force_stop()
            bus.set_state("idle", subtitle="Stopped.")
            return {"status": "stopped", "intent": "STOP", "response": "Stopped."}

        router = get_router()
        res = router.process(text)
        status = str(res.get("status", "success"))
        resp_text = str(res.get("response") or "")
        if status in ("queued_outbox", "approval_required", "confirmation_required"):
            bus.set_state("confirming", subtitle=resp_text)
        elif status == "error":
            bus.set_state("error", subtitle=resp_text or "Error")
        else:
            bus.set_state("idle", subtitle=resp_text)
        bus.set_ticker(f"{res.get('intent', 'OK')} · {resp_text[:72]}")
        return res
    except Exception as exc:
        err = str(exc)
        bus.set_state("error", subtitle=err)
        return {"status": "error", "response": err}


def _apply_confirm_sync(body: ConfirmIn) -> Dict[str, Any]:
    from Brain.outbox import get_outbox
    from Brain.policy import get_approval_manager, get_policy_state

    bus = get_hud_bus()
    cards = {c["id"]: c for c in bus.list_cards()}
    card = cards.get(body.card_id)
    payload = dict((card or {}).get("payload") or {})

    # Case 0: Phase C3 Declarative Integration Risk Gate / Secret Vault
    try:
        from Brain.integrations_loader import get_integration_manager
        im = get_integration_manager()
        if im.has_pending_gate(body.card_id):
            res = im.resolve_gate(body.card_id, approved=body.approved, edited_args=body.edited_args)
            ok = res.get("status") not in ("error", "cancelled")
            if res.get("status") not in ("confirmation_required", "secret_required"):
                bus.set_state("idle" if ok else "error", subtitle=res.get("response", ""))
            return res
    except Exception:
        pass

    # Case 1: Outbox item confirmation card (supports inline user arg edits)
    outbox_id = payload.get("outbox_id")
    if outbox_id is not None:
        ob = get_outbox()
        item_id = int(outbox_id)
        if not body.approved:
            ob.reset_followup()
            res = ob.reject(item_id)
            bus.remove_card(body.card_id)
            bus.set_state("idle", subtitle="Cancelled.")
            return {"status": "cancelled", "id": item_id, "response": "Cancelled.", "detail": res}

        if body.edited_args:
            it = ob.get_item(item_id)
            if it and it.get("status") == "pending":
                merged = dict(it.get("payload") or {})
                merged.update(body.edited_args)
                if "message" in body.edited_args and "user_input" in merged:
                    target = merged.get("contact") or it.get("target") or "contact"
                    merged["user_input"] = f"whatsapp {target} saying {body.edited_args['message']}"
                with ob._lock:
                    ob._conn.execute(
                        "UPDATE outbox_items SET payload_json = ?, subject = ?, preview = ? WHERE id = ?",
                        (
                            json.dumps(merged, ensure_ascii=False, default=str),
                            str(merged.get("subject", it.get("subject", ""))),
                            str(merged.get("message") or merged.get("body") or it.get("preview", ""))[:180],
                            item_id,
                        ),
                    )
                    ob._conn.commit()
        ob.reset_followup()
        bus.set_state("executing", subtitle="Executing approved action...")
        res = ob.approve(item_id)
        bus.remove_card(body.card_id)
        ok = res.get("status") == "success"
        bus.set_state("idle" if ok else "error", subtitle=res.get("response", "Done."))
        return {"status": res.get("status", "success"), "id": item_id, "response": "Done." if ok else res.get("response", ""), "detail": res}

    # Case 2: Stage 1 Policy PendingApprovalManager card
    am = get_approval_manager()
    if am.is_active():
        if not body.approved:
            res = am.handle_answer("no", policy=get_policy_state())
            bus.remove_card(body.card_id)
            bus.set_state("idle", subtitle=res.get("response", "Cancelled."))
            return res
        if body.edited_args:
            with am._lock:
                am._params.update(body.edited_args)
        bus.set_state("executing", subtitle="Executing...")
        res = am.handle_answer("yes", policy=get_policy_state())
        bus.remove_card(body.card_id)
        bus.set_state("idle" if res.get("status") != "error" else "error", subtitle=res.get("response", "Done."))
        return res

    # Fallback: generic confirmation card dismissal
    bus.remove_card(body.card_id)
    bus.set_state("idle", subtitle="Done." if body.approved else "Cancelled.")
    return {"status": "success" if body.approved else "cancelled", "response": "Done." if body.approved else "Cancelled."}


@app.get("/health")
@app.get("/api/health")
def api_health() -> Dict[str, Any]:
    voice_info: Dict[str, Any] = {}
    try:
        from TextToSpeech.Fast_DF_TTS import get_voice_profile_info
        voice_info = get_voice_profile_info()
    except Exception:
        voice_info = {}
    return {"status": "ok", "assistant": "BEO", "spa_built": (_DIST_DIR / "index.html").exists(), "voice": voice_info}


@app.get("/api/state")
def api_state() -> Dict[str, Any]:
    return get_hud_bus().get_snapshot()


@app.post("/api/command")
async def api_command(body: CommandIn) -> Dict[str, Any]:
    if not body.text.strip():
        raise HTTPException(status_code=400, detail="Empty command")
    return await run_in_threadpool(_execute_command_sync, body.text.strip())


@app.post("/api/confirm")
async def api_confirm(body: ConfirmIn) -> Dict[str, Any]:
    return await run_in_threadpool(_apply_confirm_sync, body)


@app.post("/api/card")
def api_upsert_card(body: CardCreateIn) -> Dict[str, Any]:
    card = get_hud_bus().upsert_card(
        card_type=body.card_type,
        title=body.title,
        payload=body.payload,
        card_id=body.card_id,
        minimized=body.minimized,
    )
    return {"status": "ok", "card": card}


@app.post("/api/card/{card_id}/minimize")
def api_minimize_card(card_id: str, body: MinimizeIn) -> Dict[str, Any]:
    card = get_hud_bus().set_card_minimized(card_id, body.minimized)
    if not card:
        raise HTTPException(status_code=404, detail="Card not found")
    try:
        from Brain.context_graph import get_context_graph
        if not body.minimized:
            get_context_graph().touch_focus(card_id)
    except Exception:
        pass
    return {"status": "ok", "card": card}


@app.delete("/api/card/{card_id}")
def api_delete_card(card_id: str) -> Dict[str, Any]:
    ok = get_hud_bus().remove_card(card_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Card not found")
    try:
        from Brain.context_graph import get_context_graph
        get_context_graph().remove_focus(card_id)
    except Exception:
        pass
    return {"status": "ok", "removed": card_id}


@app.post("/api/workspace/demo")
def api_demo_cards() -> Dict[str, Any]:
    """Spawn sample GlanceCard, ConfirmationCard, and WebGL3DCard for HUD inspection."""
    bus = get_hud_bus()
    bus.upsert_card(
        card_type="glance",
        card_id="demo_glance",
        title="System Telemetry Glance",
        payload={
            "header": "BEO Core Status",
            "subtitle": "All local + cloud subsystems nominal",
            "accent": "emerald",
            "badge_row": [{"label": "Tier 0 Ready", "tone": "emerald"}, {"label": "Voice Armed", "tone": "cyan"}],
            "metric_row": [
                {"label": "Slot 1", "value": "Gemini", "delta": "1.2s"},
                {"label": "Memory", "value": "FTS5", "delta": "WAL"},
                {"label": "Guard", "value": "Active", "delta": "T0-T3"},
            ],
            "progress_bar": {"label": "RAM Budget", "value": 42, "max": 100},
        },
    )
    bus.upsert_card(
        card_type="webgl3d",
        card_id="demo_3d",
        title="Orbital Core Viewport",
        payload={"preset": "torus_knot", "wireframe": True, "color": "#00F0FF", "caption": "Interactive WebGL viewport (OrbitControls)."},
    )
    bus.upsert_card(
        card_type="confirmation",
        card_id="demo_confirm",
        title="Risk Gate Preview",
        payload={
            "tool": "send_whatsapp",
            "access_level": "destructive",
            "risk_summary": "Preview confirmation card with inline editable payload.",
            "fields": [
                {"name": "contact", "label": "Recipient", "value": "Rahul", "type": "text"},
                {"name": "message", "label": "Message", "value": "hi", "type": "textarea"},
            ],
        },
    )
    bus.set_state("confirming", subtitle="Workspace demo loaded.")
    return {"status": "ok", "cards": len(bus.list_cards())}


# ── Phase C2: Vision AR & Screen Overlay Routes ─────────────────────────────

@app.get("/api/vision/state")
def api_vision_state() -> Dict[str, Any]:
    from Brain.vision_ar import get_vision_ar
    return get_vision_ar().get_state()


@app.post("/api/vision/frame")
async def api_vision_frame(frame: UploadFile = File(...)) -> Dict[str, Any]:
    from Brain.vision_ar import get_vision_ar
    raw = await frame.read()
    return await run_in_threadpool(get_vision_ar().ground_frame, raw)


class TeachIn(BaseModel):
    goal: str


class CircleIn(BaseModel):
    left: int
    top: int
    width: int
    height: int
    question: str = "What is this and how can I use or fix it?"


@app.post("/api/overlay/teach")
async def api_overlay_teach(body: TeachIn) -> Dict[str, Any]:
    from UI.screen_overlay import get_overlay_controller
    return await run_in_threadpool(get_overlay_controller().teach_and_draw, body.goal)


@app.post("/api/overlay/circle")
async def api_overlay_circle(body: CircleIn) -> Dict[str, Any]:
    from UI.screen_overlay import get_overlay_controller
    return await run_in_threadpool(
        get_overlay_controller().circle_to_ask,
        (body.left, body.top, body.width, body.height),
        body.question,
    )


@app.post("/api/overlay/next_step")
def api_overlay_next_step() -> Dict[str, Any]:
    from UI.screen_overlay import get_overlay_controller
    step = get_overlay_controller().next_step()
    return {"status": "ok", "step": step}


# ── Phase C4: ConPTY, Outreach, Meeting Copilot & Live Telemetry Routes ─────

class ConPTYSpawnIn(BaseModel):
    command: str = "powershell.exe -NoLogo"
    cwd: Optional[str] = None
    minimized: bool = False


class ConPTYInputIn(BaseModel):
    data: str


@app.post("/api/conpty/spawn")
def api_conpty_spawn(body: ConPTYSpawnIn) -> Dict[str, Any]:
    from Brain.conpty_agent import get_conpty_manager
    sess = get_conpty_manager().spawn_session(command=body.command, cwd=body.cwd, minimized=body.minimized)
    return {"status": "ok", "session_id": sess.session_id, "card_id": sess.card_id}


@app.post("/api/conpty/{session_id}/input")
def api_conpty_input(session_id: str, body: ConPTYInputIn) -> Dict[str, Any]:
    from Brain.conpty_agent import get_conpty_manager
    sess = get_conpty_manager().get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    ok = sess.write(body.data)
    return {"status": "ok" if ok else "error"}


@app.post("/api/conpty/{session_id}/kill")
def api_conpty_kill(session_id: str) -> Dict[str, Any]:
    from Brain.conpty_agent import get_conpty_manager
    sess = get_conpty_manager().get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    sess.kill()
    return {"status": "stopped", "session_id": session_id}


class OutreachDraftEditIn(BaseModel):
    to: Optional[str] = None
    subject: Optional[str] = None
    body: Optional[str] = None


class OutreachSendIn(BaseModel):
    draft_id: Optional[str] = None


@app.put("/api/outreach/{batch_id}/draft/{draft_id}")
def api_outreach_edit(batch_id: str, draft_id: str, body: OutreachDraftEditIn) -> Dict[str, Any]:
    from Brain.outreach_engine import get_outreach_manager
    ok = get_outreach_manager().update_draft(batch_id, draft_id, to=body.to, subject=body.subject, body=body.body)
    return {"status": "ok" if ok else "not_found"}


@app.post("/api/outreach/{batch_id}/draft/{draft_id}/regenerate")
async def api_outreach_regen(batch_id: str, draft_id: str) -> Dict[str, Any]:
    from Brain.outreach_engine import get_outreach_manager
    res = await run_in_threadpool(get_outreach_manager().regenerate_draft, batch_id, draft_id)
    return {"status": "ok" if res else "not_found", "draft": res}


@app.delete("/api/outreach/{batch_id}/draft/{draft_id}")
def api_outreach_del_draft(batch_id: str, draft_id: str) -> Dict[str, Any]:
    from Brain.outreach_engine import get_outreach_manager
    ok = get_outreach_manager().delete_draft(batch_id, draft_id)
    return {"status": "ok" if ok else "not_found"}


@app.post("/api/outreach/{batch_id}/send")
def api_outreach_send(batch_id: str, body: OutreachSendIn) -> Dict[str, Any]:
    from Brain.outreach_engine import get_outreach_manager
    return get_outreach_manager().queue_for_send(batch_id, draft_id=body.draft_id)


@app.delete("/api/outreach/{batch_id}")
def api_outreach_del_all(batch_id: str) -> Dict[str, Any]:
    from Brain.outreach_engine import get_outreach_manager
    ok = get_outreach_manager().delete_all(batch_id)
    return {"status": "ok" if ok else "not_found"}


@app.post("/api/copilot/toggle")
def api_copilot_toggle() -> Dict[str, Any]:
    from Brain.live_awareness import get_meeting_copilot
    mc = get_meeting_copilot()
    return mc.stop() if mc.active else mc.start()


@app.post("/api/copilot/suggest")
async def api_copilot_suggest() -> Dict[str, Any]:
    from Brain.live_awareness import get_meeting_copilot
    return await run_in_threadpool(get_meeting_copilot().suggest_next_reply)


@app.get("/api/telemetry")
def api_telemetry() -> Dict[str, Any]:
    from Brain.live_awareness import build_telemetry_payload
    return build_telemetry_payload()


@app.post("/api/telemetry/open")
def api_telemetry_open() -> Dict[str, Any]:
    from Brain.live_awareness import open_telemetry_card
    return open_telemetry_card()


class SwarmRunIn(BaseModel):
    goal: str


@app.post("/api/swarm/run")
async def api_swarm_run(body: SwarmRunIn) -> Dict[str, Any]:
    from Brain.swarm_orchestrator import get_swarm_orchestrator
    return await get_swarm_orchestrator().run_swarm_async(body.goal)


class VoiceToggleIn(BaseModel):
    active: Optional[bool] = None


@app.post("/api/voice/toggle")
def api_voice_toggle(body: Optional[VoiceToggleIn] = None) -> Dict[str, Any]:
    from SpeechToText.SpeechToText_python import get_hud_voice_listener
    bus = get_hud_bus()
    listener = get_hud_voice_listener(on_command=_execute_command_sync)
    cur_active = bool(bus.get_snapshot()["hud"].get("mic_active"))
    target_active = (not cur_active) if (body is None or body.active is None) else bool(body.active)
    listener.set_paused(not target_active, arm_direct_sec=12.0)
    bus.update_hud(mic_active=target_active)
    if target_active:
        bus.set_state("listening", subtitle="Listening...")
    else:
        bus.set_audio_level(0.0)
        bus.set_state("idle", subtitle="")
    return {"status": "ok", "mic_active": target_active}


@app.post("/api/overlay/clear")
def api_overlay_clear() -> Dict[str, Any]:
    from UI.screen_overlay import get_overlay_controller
    return get_overlay_controller().clear_overlay()


class _BrowserMicBridge:
    """Buffers 16kHz PCM16 audio chunks streamed over /ws from browser getUserMedia."""

    def __init__(self) -> None:
        from collections import deque
        self._lock = threading.Lock()
        self._pre_roll: deque = deque(maxlen=8)
        self._chunks: list = []
        self._speech_started = False
        self._last_speech_ts = 0.0
        self._speech_start_ts = 0.0
        self._noise_rms = 0.004
        self._vad = None

    def process_chunk(self, pcm16_b64: str, sample_rate: int = 16000) -> Optional[str]:
        import numpy as np
        from SpeechToText.SpeechToText_python import (
            _transcribe_with_fallback,
            get_hud_voice_listener,
            resample_to_16k,
        )
        from SpeechToText.voice_pipeline import SileroVADDetector, compute_normalized_level, emit_endpoint_chime

        if not pcm16_b64:
            return None
        raw = base64.b64decode(pcm16_b64)
        if len(raw) < 4:
            return None
        pcm = np.frombuffer(raw[: len(raw) - (len(raw) % 2)], dtype="<i2")
        f16 = resample_to_16k(pcm, sample_rate or 16000, 16000)
        if f16.size == 0:
            return None

        bus = get_hud_bus()
        audio_bytes: Optional[bytes] = None
        with self._lock:
            if self._vad is None:
                self._vad = SileroVADDetector()
            rms = float(np.sqrt(np.mean(f16 * f16)))
            signs = np.signbit(f16)
            zcr = float(np.mean(signs[1:] != signs[:-1])) if f16.size > 2 else 0.0
            voiced_zcr = 0.01 <= zcr <= 0.45
            level = compute_normalized_level(f16)
            is_sp = self._vad.is_speech(f16[:512] if f16.size >= 512 else f16, sample_rate=16000)
            start_thresh = max(0.0055, self._noise_rms * 2.1)
            cont_thresh = max(0.0040, self._noise_rms * 1.5)
            adaptive_speech = (rms >= (cont_thresh if self._speech_started else start_thresh) and voiced_zcr) or (
                rms >= max(0.012, self._noise_rms * 2.8)
            )
            pcm_i16 = np.clip(f16 * 32767.0, -32768.0, 32767.0).astype("<i2")
            now = time.monotonic()

            if is_sp or adaptive_speech:
                if not self._speech_started:
                    self._speech_started = True
                    self._speech_start_ts = now
                    if self._pre_roll:
                        self._chunks.extend(self._pre_roll)
                        self._pre_roll.clear()
                    bus.update_hud(mic_active=True)
                    bus.set_state("listening", subtitle="Listening...")
                bus.set_audio_level(max(level, min(1.0, rms * 14.0)))
                self._last_speech_ts = now
                self._chunks.append(pcm_i16)
                if (now - self._speech_start_ts) >= 8.0:
                    audio_bytes = np.concatenate(self._chunks).tobytes()
                    self._chunks.clear()
                    self._speech_started = False
            elif self._speech_started:
                self._chunks.append(pcm_i16)
                if (now - self._last_speech_ts) >= 0.60:
                    audio_bytes = np.concatenate(self._chunks).tobytes()
                    self._chunks.clear()
                    self._speech_started = False
            else:
                self._pre_roll.append(pcm_i16)
                self._noise_rms = max(0.0004, min(0.005, 0.92 * self._noise_rms + 0.08 * rms))

        if audio_bytes:
            emit_endpoint_chime()
            bus.set_audio_level(0.0)
            text = _transcribe_with_fallback(audio_bytes, 16000)
            if text:
                get_hud_voice_listener(on_command=_execute_command_sync)._dispatch_transcription(text)
                return text
        return None


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    bus = get_hud_bus()
    loop = asyncio.get_running_loop()
    q = bus.subscribe(loop)
    mic_bridge = _BrowserMicBridge()
    try:
        await ws.send_json(bus.get_snapshot())

        async def _sender():
            while True:
                ev = await q.get()
                await ws.send_json(ev)

        async def _receiver():
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                mtype = msg.get("type")
                if mtype == "user_text_command" and msg.get("source") == "circle_to_ask":
                    from UI.screen_overlay import get_overlay_controller
                    asyncio.create_task(run_in_threadpool(get_overlay_controller().analyze_circle_payload, msg))
                elif mtype in ("command", "user_text_command") and msg.get("text"):
                    asyncio.create_task(run_in_threadpool(_execute_command_sync, str(msg["text"])))
                elif mtype == "mic_toggle":
                    from SpeechToText.SpeechToText_python import get_hud_voice_listener
                    active = bool(msg.get("active", True))
                    get_hud_voice_listener(on_command=_execute_command_sync).set_paused(not active, arm_direct_sec=12.0)
                    bus.update_hud(mic_active=active)
                    if active:
                        bus.set_state("listening", subtitle="Listening...")
                    else:
                        bus.set_audio_level(0.0)
                        bus.set_state("idle", subtitle="")
                elif mtype == "mic_level":
                    lvl = float(msg.get("audio_level") or 0.0)
                    hearing = bool(msg.get("hearing"))
                    if hearing and bus.get_snapshot()["hud"].get("state") == "idle":
                        bus.set_state("listening")
                    bus.set_audio_level(lvl)
                elif mtype == "mic_audio_chunk" and msg.get("pcm16_b64"):
                    asyncio.create_task(
                        run_in_threadpool(
                            mic_bridge.process_chunk,
                            str(msg["pcm16_b64"]),
                            int(msg.get("sample_rate") or 16000),
                        )
                    )

        send_task = asyncio.create_task(_sender())
        recv_task = asyncio.create_task(_receiver())
        done, pending = await asyncio.wait([send_task, recv_task], return_when=asyncio.FIRST_COMPLETED)
        for p in pending:
            p.cancel()
        for d in done:
            d.exception() if not d.cancelled() else None
    except WebSocketDisconnect:
        pass
    finally:
        bus.unsubscribe(q)


if (_DIST_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(_DIST_DIR / "assets")), name="assets")


@app.get("/{full_path:path}")
def serve_spa(full_path: str = ""):
    index_file = _DIST_DIR / "index.html"
    if not index_file.exists():
        return JSONResponse(
            status_code=200,
            content={"message": "BEO HUD API running. Build frontend (`cd frontend && npm run build`) for SPA UI."},
        )
    candidate = (_DIST_DIR / full_path).resolve() if full_path else index_file
    if full_path and candidate.exists() and candidate.is_file() and str(candidate).startswith(str(_DIST_DIR.resolve())):
        return FileResponse(str(candidate))
    return FileResponse(str(index_file))


def launch_hud_app_window(url: str = "http://127.0.0.1:8000") -> bool:
    """Open the Rose Spatial HUD as a frameless Edge or Chrome --app window."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("msedge") or "",
        shutil.which("chrome") or "",
    ]
    for exe in candidates:
        if exe and os.path.exists(exe):
            try:
                subprocess.Popen(
                    [exe, f"--app={url}", "--window-size=1440,900"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
            except Exception:
                continue
    return False


def start_hud_server_thread(host: str = "127.0.0.1", port: int = 8000, open_window: bool = False) -> threading.Thread:
    import uvicorn

    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    th = threading.Thread(target=server.run, name="BeoHudServer", daemon=True)
    th.start()
    if open_window:
        threading.Timer(1.2, lambda: launch_hud_app_window(f"http://{host}:{port}")).start()
    return th


if __name__ == "__main__":
    import atexit
    import sys as _sys

    default_port = int(os.getenv("BEO_HUD_PORT", "8000"))
    parser = argparse.ArgumentParser(description="Run BEO Rose Spatial HUD server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=default_port)
    parser.add_argument("--open", action="store_true", help="Launch frameless Edge/Chrome --app window")
    parser.add_argument("--with-overlay", action="store_true", help="Launch PyQt6 transparent desktop overlay")
    args = parser.parse_args()
    overlay_proc = None
    if args.with_overlay:
        overlay_script = _ROOT_DIR / "overlay" / "screen_overlay.py"
        if overlay_script.exists():
            overlay_proc = subprocess.Popen([_sys.executable, str(overlay_script), f"ws://{args.host}:{args.port}/ws"])
            atexit.register(lambda: overlay_proc.terminate() if overlay_proc and overlay_proc.poll() is None else None)
    if args.open:
        threading.Timer(1.2, lambda: launch_hud_app_window(f"http://{args.host}:{args.port}")).start()
    import uvicorn
    uvicorn.run(app, host=args.host, port=args.port)
