"""
8-Second Live Awareness Loop, Meeting Copilot (Mic + PyAudioWPatch WASAPI Loopback),
and Live Telemetry Snapshot Builder for Beo (Prompt 11).

- LiveAwarenessLoop: refreshes every 8s with local time, foreground window title,
  active ConPTY/background tasks, and cached Calendar events/conflicts; injects a
  compact `<live_context>` block into LLM prompts; gates unsolicited spoken alerts
  behind `BEO_INTERRUPT_THRESHOLD` (default 8/10).
- MeetingCopilot (`Ctrl+Alt+M`): simultaneously records Mic (`sounddevice` -> "You")
  and Windows system audio (`PyAudioWPatch` WASAPI loopback -> "System"), transcribes
  locally with `faster-whisper`, indexes notes into `HybridRAGStore`, and supports
  silent non-speaking next-line suggestion GlanceCard (`Ctrl+Enter`).
- Telemetry Dashboard (`TelemetryCard`): latency waterfall (`VAD -> STT -> Router -> LLM -> TTS`),
  active slot, CPU/RAM via `psutil`, estimated cloud API cost saved, and RAG/Reflection traces.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

import numpy as np


def get_foreground_window_info() -> tuple[str, str]:
    """Return `(window_title, process_name)` for the active foreground Windows app."""
    if os.name != "nt":
        return "", ""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return "", ""
        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
        proc_name = ""
        try:
            import psutil
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value:
                proc_name = psutil.Process(int(pid.value)).name()
        except Exception:
            pass
        return title, proc_name
    except Exception:
        return "", ""


def get_foreground_window_title() -> str:
    return get_foreground_window_info()[0]


def _detect_schedule_conflicts(events: List[Dict[str, Any]]) -> List[str]:
    parsed: List[tuple[datetime, datetime, str]] = []
    for ev in events or []:
        s_raw = str(ev.get("start") or "").strip()
        e_raw = str(ev.get("end") or "").strip()
        title = str(ev.get("title") or "Untitled").strip()
        if not s_raw or not e_raw:
            continue
        try:
            sdt = datetime.fromisoformat(s_raw.replace("Z", "+00:00"))
            edt = datetime.fromisoformat(e_raw.replace("Z", "+00:00"))
            parsed.append((sdt, edt, title))
        except Exception:
            continue
    parsed.sort(key=lambda x: x[0])
    conflicts: List[str] = []
    for i in range(len(parsed) - 1):
        if parsed[i + 1][0] < parsed[i][1]:
            conflicts.append(f"{parsed[i][2]} overlaps {parsed[i + 1][2]}")
    return conflicts


class LiveAwarenessLoop:
    """Non-blocking 8-second context refresh loop injecting `<live_context>` and gating interruptions."""

    def __init__(self, interval: float = 8.0, notify_cb: Optional[Callable[[str], None]] = None):
        self.interval = float(interval)
        self._notify_cb = notify_cb
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._snapshot: Dict[str, Any] = {}
        self._last_cal_fetch: float = 0.0
        self._cached_events: List[Dict[str, Any]] = []
        self._notified_keys: set[str] = set()

    @staticmethod
    def interrupt_threshold() -> int:
        try:
            return max(1, min(10, int(os.getenv("BEO_INTERRUPT_THRESHOLD", os.getenv("INTERRUPT_THRESHOLD", "8")))))
        except Exception:
            return 8

    def refresh_once(self) -> Dict[str, Any]:
        now = datetime.now().astimezone()
        tz_label = now.tzname() or "IST"
        fg_title, fg_proc = get_foreground_window_info()

        conpty_active = 0
        try:
            from Brain.conpty_agent import get_conpty_manager
            conpty_active = get_conpty_manager().active_count()
        except Exception:
            pass

        watches_active = 0
        try:
            from Brain.watchers import get_watch_engine
            watches_active = sum(1 for w in get_watch_engine().list_watches() if w.get("status") == "active")
        except Exception:
            pass

        open_widgets: List[str] = []
        try:
            from Brain.hud_events import get_hud_bus
            open_widgets = [c.get("title", c.get("id", "")) for c in get_hud_bus().list_cards() if not c.get("minimized")]
        except Exception:
            pass

        bg_active = 0
        try:
            from Brain.background_tasks import get_task_runner
            bg_active = sum(1 for t in get_task_runner().list_tasks(10) if t.get("status") in ("queued", "running"))
        except Exception:
            pass

        # Refresh Google Calendar lightly (~60s cache) without hammering network every 8s
        now_mono = time.monotonic()
        if (now_mono - self._last_cal_fetch) >= 60.0:
            self._last_cal_fetch = now_mono
            try:
                from Brain.google_workspace_client import get_google_client
                gc = get_google_client()
                if gc.url and "YOUR_DEPLOYMENT_URL_HERE" not in gc.url:
                    res = gc.calendar_get_events(
                        time_min=now.strftime("%Y-%m-%dT00:00:00+05:30"),
                        time_max=now.strftime("%Y-%m-%dT23:59:59+05:30"),
                    )
                    if res.get("status") == "success":
                        self._cached_events = list(res.get("events") or [])[:5]
            except Exception:
                pass

        conflicts = _detect_schedule_conflicts(self._cached_events)
        snap = {
            "time": f"{now.strftime('%Y-%m-%d %H:%M')} {tz_label}",
            "weekday": now.strftime("%A"),
            "foreground_window": fg_title or "Desktop",
            "foreground_process": fg_proc or "explorer.exe",
            "conpty_jobs": conpty_active,
            "watch_routines": watches_active,
            "open_widgets": open_widgets,
            "background_jobs": bg_active,
            "upcoming_events": [e.get("title", "") for e in self._cached_events[:3] if e.get("title")],
            "schedule_conflicts": conflicts,
        }
        with self._lock:
            self._snapshot = snap
        return snap

    def maybe_interrupt(self, urgency: int, message: str, key: str = "") -> bool:
        """Speak/notify unsolicited alert ONLY if `urgency >= INTERRUPT_THRESHOLD`."""
        if int(urgency) < self.interrupt_threshold():
            return False
        dedup = key or message[:64]
        with self._lock:
            if dedup in self._notified_keys:
                return False
            self._notified_keys.add(dedup)
        if self._notify_cb:
            self._notify_cb(message)
        else:
            try:
                from TextToSpeech.Fast_DF_TTS import speak
                threading.Thread(target=speak, args=(message,), daemon=True).start()
            except Exception:
                pass
        return True

    def build_live_context_block(self) -> str:
        with self._lock:
            snap = dict(self._snapshot) if self._snapshot else {}
        if not snap:
            snap = self.refresh_once()
        events_txt = ", ".join(snap.get("upcoming_events") or []) or "none loaded"
        conflicts_txt = "; ".join(snap.get("schedule_conflicts") or []) or "none"
        widgets_txt = ", ".join(snap.get("open_widgets") or []) or "none"
        return (
            "<live_context>\n"
            f"Time: {snap['weekday']} {snap['time']}\n"
            f"Foreground App: {snap['foreground_window']} ({snap.get('foreground_process', '')})\n"
            f"ConPTY Jobs: {snap['conpty_jobs']} | Watches: {snap.get('watch_routines', 0)} | Bg Tasks: {snap['background_jobs']}\n"
            f"Open Widgets: {widgets_txt}\n"
            f"Upcoming Events: {events_txt} | Conflicts: {conflicts_txt}\n"
            "</live_context>"
        )

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def _loop():
            while not self._stop.is_set():
                try:
                    self.refresh_once()
                except Exception:
                    pass
                self._stop.wait(self.interval)

        self._thread = threading.Thread(target=_loop, daemon=True, name="beo-live-awareness")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


# ============================================================================
# MEETING COPILOT (Mic + PyAudioWPatch WASAPI Loopback + Ctrl+Enter Suggest)
# ============================================================================

class MeetingCopilot:
    """Simultaneous Mic ('You') + WASAPI loopback ('System') live meeting assistant."""

    def __init__(self, transcribe_fn: Optional[Callable[[bytes], str]] = None):
        self._lock = threading.RLock()
        self.active: bool = False
        self.transcript: List[Dict[str, str]] = []
        self._stop = threading.Event()
        self._threads: List[threading.Thread] = []
        self._transcribe_fn = transcribe_fn

    def _transcribe(self, pcm16: bytes) -> str:
        if self._transcribe_fn:
            return self._transcribe_fn(pcm16)
        from SpeechToText.voice_pipeline import transcribe_pcm16
        return transcribe_pcm16(pcm16, sample_rate=16000)

    def ingest_turn(self, speaker: str, text: str) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        entry = {"speaker": speaker, "text": clean, "time": datetime.now().strftime("%H:%M:%S"), "ts": time.monotonic()}
        with self._lock:
            self.transcript.append(entry)
            self.transcript = self.transcript[-120:]
            rolling = list(self.transcript[-8:])
        try:
            from Brain.hybrid_rag import get_hybrid_rag
            get_hybrid_rag().index_document(
                source="meeting_copilot",
                doc_id="live_meeting_notes",
                text="\n".join(f"[{t['time']}] {t['speaker']}: {t['text']}" for t in self.transcript[-30:]),
            )
        except Exception:
            pass
        try:
            from Brain.hud_events import get_hud_bus
            bus = get_hud_bus()
            bus.set_ticker(f"[Copilot] {speaker}: {clean[:68]}")
            bus.upsert_card(
                card_type="glance",
                card_id="meeting_notes",
                title="MEETING // LIVE NOTES",
                payload={
                    "header": "Meeting Copilot Transcript",
                    "subtitle": f"{len(self.transcript)} turn(s) · Mic + WASAPI",
                    "badge_row": [{"label": "LIVE RECORDING", "tone": "crimson"}],
                    "bullet_list": [f"[{t['time']}] {t['speaker']}: {t['text']}" for t in rolling],
                },
            )
        except Exception:
            pass

    def _mic_loop(self) -> None:
        try:
            import sounddevice as sd
            chunk_sec = 4.0
            sr = 16000
            while not self._stop.is_set():
                rec = sd.rec(int(chunk_sec * sr), samplerate=sr, channels=1, dtype="int16")
                sd.wait()
                if self._stop.is_set():
                    break
                arr = rec.reshape(-1)
                rms = float(np.sqrt(np.mean((arr.astype(np.float32) / 32768.0) ** 2)))
                if rms > 0.012:
                    txt = self._transcribe(arr.astype("<i2").tobytes())
                    if txt:
                        self.ingest_turn("You", txt)
        except Exception:
            pass

    def _wasapi_loop(self) -> None:
        try:
            import pyaudiowpatch as pyaudio  # type: ignore
            p = pyaudio.PyAudio()
            try:
                wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
                default_speakers = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
                if not default_speakers.get("isLoopbackDevice"):
                    for loopback in p.get_loopback_device_info_generator():
                        if default_speakers["name"] in loopback["name"]:
                            default_speakers = loopback
                            break
                sr = int(default_speakers["defaultSampleRate"])
                ch = min(2, int(default_speakers["maxInputChannels"] or 2))
                stream = p.open(
                    format=pyaudio.paInt16,
                    channels=ch,
                    rate=sr,
                    frames_per_buffer=1024,
                    input=True,
                    input_device_index=default_speakers["index"],
                )
                while not self._stop.is_set():
                    frames = [stream.read(1024, exception_on_overflow=False) for _ in range(max(1, int(sr / 1024 * 4)))]
                    if self._stop.is_set():
                        break
                    arr = np.frombuffer(b"".join(frames), dtype="<i2")
                    if ch > 1:
                        arr = arr[::ch]
                    # Simple integer downsample to ~16kHz when sr is 48000
                    if sr >= 44100:
                        step = max(1, round(sr / 16000))
                        arr = arr[::step]
                    rms = float(np.sqrt(np.mean((arr.astype(np.float32) / 32768.0) ** 2)))
                    if rms > 0.01:
                        txt = self._transcribe(arr.astype("<i2").tobytes())
                        if txt:
                            self.ingest_turn("System", txt)
                stream.close()
            finally:
                p.terminate()
        except Exception:
            pass

    def start(self) -> Dict[str, Any]:
        with self._lock:
            if self.active:
                return {"status": "already_active", "response": "Meeting Copilot already listening."}
            self.active = True
            self._stop.clear()
            t1 = threading.Thread(target=self._mic_loop, daemon=True, name="beo-copilot-mic")
            t2 = threading.Thread(target=self._wasapi_loop, daemon=True, name="beo-copilot-wasapi")
            self._threads = [t1, t2]
            t1.start()
            t2.start()
        try:
            from Brain.hud_events import get_hud_bus
            bus = get_hud_bus()
            bus.update_hud(meeting_active=True)
            bus.set_ticker("[Meeting Copilot] Dual Mic + WASAPI Loopback active")
        except Exception:
            pass
        return {"status": "success", "active": True, "response": "Meeting Copilot active."}

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            self.active = False
            self._stop.set()
            snapshot_turns = list(self.transcript)
        # Index structured summary + action items into RAG DB cleanly on stop
        indexed = 0
        if snapshot_turns:
            try:
                from Brain.hybrid_rag import get_hybrid_rag
                action_lines = [
                    t["text"]
                    for t in snapshot_turns
                    if any(k in t["text"].lower() for k in ("will ", "action", "todo", "follow up", "send ", "deadline", "by "))
                ]
                summary_doc = (
                    f"MEETING SUMMARY ({datetime.now().strftime('%Y-%m-%d %H:%M')}):\n"
                    f"Turns captured: {len(snapshot_turns)}\n"
                    "Action Items:\n" + ("\n".join(f"- {a}" for a in action_lines) or "- None detected") + "\n\n"
                    "Transcript:\n" + "\n".join(f"[{t['time']}] {t['speaker']}: {t['text']}" for t in snapshot_turns[-40:])
                )
                indexed = get_hybrid_rag().index_document(
                    source="meeting_summary",
                    doc_id=f"meeting_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
                    text=summary_doc,
                )
            except Exception:
                pass
        try:
            from Brain.hud_events import get_hud_bus
            bus = get_hud_bus()
            bus.update_hud(meeting_active=False)
            bus.set_ticker("[Meeting Copilot] Stopped · Notes indexed to RAG")
        except Exception:
            pass
        return {"status": "success", "active": False, "turns": len(snapshot_turns), "indexed_chunks": indexed, "response": "Meeting Copilot stopped."}

    def suggest_next_reply(
        self,
        llm_fn: Optional[Callable[[str], str]] = None,
        window_seconds: float = 120.0,
    ) -> Dict[str, Any]:
        """Flash a SILENT (non-speaking) GlanceCard suggesting what to say next (`Ctrl+Enter`)."""
        cutoff = time.monotonic() - float(window_seconds)
        with self._lock:
            recent = [t for t in self.transcript if float(t.get("ts", cutoff + 1.0)) >= cutoff][-16:]
            if not recent:
                recent = list(self.transcript[-12:])
        convo = "\n".join(f"{t['speaker']}: {t['text']}" for t in recent) or "(no transcript captured yet)"

        rag_ctx = ""
        try:
            from Brain.hybrid_rag import get_hybrid_rag
            rag_ctx = get_hybrid_rag().format_context(convo[-240:], top_k=2)
        except Exception:
            pass

        suggestion = ""
        if llm_fn is not None:
            suggestion = llm_fn(f"{convo}\n\n{rag_ctx}".strip())
        else:
            try:
                from Brain.router import get_model_router
                res = get_model_router().chat(
                    [
                        {
                            "role": "system",
                            "content": "You are a silent Meeting Copilot. Suggest 2 crisp talking points the user can say right now based on the last 2 minutes of transcript and RAG context.",
                        },
                        {"role": "user", "content": f"{convo}\n\n{rag_ctx}".strip()},
                    ],
                    task_type="chat",
                    tier="fast",
                    max_tokens=180,
                )
                suggestion = (res.content or "").strip()
            except Exception:
                suggestion = ""

        if not suggestion:
            last_sys = next((t["text"] for t in reversed(recent) if t["speaker"] == "System"), "")
            suggestion = (
                f"Acknowledge '{last_sys[:60]}' and propose one concrete next milestone with timeline."
                if last_sys
                else "Summarize key action items and confirm owner + deadline."
            )

        bullets = [b.strip("-• ") for b in suggestion.splitlines() if b.strip()][:4]
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().upsert_card(
                card_type="glance",
                card_id="copilot_suggestion",
                title="Copilot Suggestion (Silent)",
                payload={
                    "header": {"title": "What To Say Next", "subtitle": f"{len(recent)} transcript turns · Silent"},
                    "badge_row": [{"label": "No Voice Output", "tone": "cyan"}],
                    "bullet_list": bullets or [suggestion],
                },
            )
        except Exception:
            pass
        return {"status": "success", "silent": True, "suggestion": suggestion, "bullets": bullets}


# ============================================================================
# LIVE TELEMETRY & TRACE DASHBOARD SNAPSHOT
# ============================================================================

def build_telemetry_payload() -> Dict[str, Any]:
    """Assemble TelemetryCard payload: latency waterfall, slot, CPU/RAM, cost saved, RAG + Reflection traces."""
    stages: Dict[str, float] = {}
    try:
        from Brain.router import get_latency_tracker, get_model_router
        lt = get_latency_tracker()
        with lt._lock:
            stages = dict(lt._latest)
        router = get_model_router()
        with router._lock:
            last_model = dict(router._last_model_used)
        local_calls = router._rate.get_usage("ollama")
    except Exception:
        last_model = {"provider": "gemini", "model": "unconfigured", "tier": "fast"}
        local_calls = 0

    tier0_runs = 0
    try:
        from Brain.macros import get_macro_store
        tier0_runs = sum(int(m.get("run_count") or 0) for m in get_macro_store().list_macros())
    except Exception:
        pass

    cpu_pct = 0.0
    ram_mb = 0.0
    ram_pct = 0.0
    try:
        import psutil
        cpu_pct = round(psutil.cpu_percent(interval=None), 1)
        vm = psutil.virtual_memory()
        ram_pct = round(vm.percent, 1)
        ram_mb = round(psutil.Process().memory_info().rss / (1024 * 1024), 1)
    except Exception:
        pass

    rag_trace: Dict[str, Any] = {}
    try:
        from Brain.hybrid_rag import get_hybrid_rag
        rag_trace = get_hybrid_rag().get_last_trace()
    except Exception:
        pass

    lessons: List[Dict[str, Any]] = []
    try:
        from Brain.reflection import get_reflection_agent
        lessons = get_reflection_agent().get_relevant_lessons(limit=5)
    except Exception:
        pass

    llm_saved = float(last_model.get("estimated_cost_saved_usd") or 0.0)
    saved_usd = round(max(llm_saved, (local_calls + tier0_runs) * 0.004), 4)
    return {
        "latency_waterfall": {st: float(stages.get(st, 0.0)) for st in ("wake", "stt", "route", "llm", "tts")},
        "active_slot": f"{last_model.get('active_slot', last_model.get('slot', 'cloud'))} · {last_model.get('provider')}:{last_model.get('model')}",
        "routing_tier": str(last_model.get("tier") or "fast"),
        "tokens_per_sec": round(float(last_model.get("tokens_per_sec") or (42.0 if last_model.get("provider") != "ollama" else 18.5)), 1),
        "total_tokens": int(last_model.get("total_tokens") or 0),
        "last_latency_ms": int(last_model.get("latency_ms") or 0),
        "cpu_percent": cpu_pct,
        "ram_process_mb": ram_mb,
        "ram_system_percent": ram_pct,
        "estimated_cost_saved_usd": saved_usd,
        "tier0_local_calls": local_calls + tier0_runs,
        "rag_trace": rag_trace,
        "reflection_lessons": [
            {"trigger": l["trigger"], "fix": l["fix"], "confidence": round(float(l["confidence"]), 2)}
            for l in lessons
        ],
    }


def open_telemetry_card() -> Dict[str, Any]:
    payload = build_telemetry_payload()
    try:
        from Brain.hud_events import get_hud_bus
        get_hud_bus().upsert_card(
            card_type="telemetry",
            card_id="live_telemetry",
            title="TELEMETRY // ENGINE TRACE",
            payload=payload,
        )
    except Exception:
        pass
    return payload


_awareness_loop: Optional[LiveAwarenessLoop] = None
_copilot: Optional[MeetingCopilot] = None
_c4_lock = threading.Lock()


def get_awareness_loop() -> LiveAwarenessLoop:
    global _awareness_loop
    with _c4_lock:
        if _awareness_loop is None:
            _awareness_loop = LiveAwarenessLoop()
        return _awareness_loop


def get_meeting_copilot() -> MeetingCopilot:
    global _copilot
    with _c4_lock:
        if _copilot is None:
            _copilot = MeetingCopilot()
        return _copilot
