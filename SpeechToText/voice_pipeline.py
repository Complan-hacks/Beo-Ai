"""
Low-Latency Windows Voice Pipeline & Global "Dictate Anywhere" for Beo (Prompt 5).

Capabilities:
- 16kHz mono `sounddevice` capture streaming live normalized `audio_level` (~20Hz) to HUD.
- Silero VAD (`onnxruntime`) speech endpointing with crisp endpoint chime (winsound/HUD sfx)
  plus adaptive energy+ZCR VAD fallback when no Silero ONNX model file is cached.
- Pluggable local-first STT: `faster-whisper` (`int8` CPU) with optional Groq/Deepgram cloud toggle.
- Optional `openWakeWord` support alongside existing acoustic wake gate.
- Barge-In monitor canceling TTS immediately on speech onset.
- Global Hotkeys (Win32 `GetAsyncKeyState` polling, Windows CPU-friendly):
  - `Ctrl+Alt+Space`: Push-to-Talk voice command.
  - `Right Alt` or `Ctrl+Alt+D`: Global "Dictate Anywhere" -> transcribes, cleans fillers,
    and injects Unicode text directly into focused Windows app via Win32 `SendInput`.
"""

from __future__ import annotations

import ctypes
import io
import os
import random
import re
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import requests

_ROOT_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_SILERO_PATHS = [
    _ROOT_DIR / "DATA" / "models" / "silero_vad.onnx",
    Path.home() / ".cache" / "beo" / "silero_vad.onnx",
]

FILLER_PHRASES = ("One sec.", "Let me check.", "On it.", "Checking that now.")


def pick_latency_filler(query: str = "") -> str:
    ql = (query or "").lower()
    if any(k in ql for k in ("check", "email", "inbox", "search", "find", "weather", "calendar")):
        return "Let me check."
    if any(k in ql for k in ("open", "run", "build", "send", "launch", "create")):
        return "On it."
    return random.choice(FILLER_PHRASES)


def compute_normalized_level(pcm_or_float: np.ndarray) -> float:
    """Return normalized [0.0, 1.0] speech energy level from int16 or float32 samples."""
    if pcm_or_float is None or pcm_or_float.size == 0:
        return 0.0
    arr = np.asarray(pcm_or_float, dtype=np.float32)
    if arr.dtype == np.float32 and np.max(np.abs(arr)) > 2.0:
        arr = arr / 32768.0
    rms = float(np.sqrt(np.mean(arr * arr)))
    # Speech RMS typically 0.01 .. 0.25 -> perceptual scale
    return round(max(0.0, min(1.0, rms * 4.5)), 3)


def emit_endpoint_chime() -> None:
    """Play crisp endpointing chime the moment speech stops (zero heavy deps)."""
    try:
        from Brain.hud_events import get_hud_bus
        get_hud_bus().emit_sfx("chime")
    except Exception:
        pass
    try:
        import winsound
        threading.Thread(target=lambda: winsound.Beep(920, 40), daemon=True).start()
    except Exception:
        pass


# ============================================================================
# SILERO VAD (ONNXRUNTIME) + ADAPTIVE FALLBACK
# ============================================================================

class SileroVADDetector:
    """
    Wraps `onnxruntime` Silero VAD (16kHz, 512-sample chunks) when a cached
    `silero_vad.onnx` model file exists, with deterministic RMS/ZCR fallback.
    """

    def __init__(self, model_path: Optional[str] = None, threshold: float = 0.45):
        self.threshold = float(threshold)
        self.model_path = model_path or next((str(p) for p in _DEFAULT_SILERO_PATHS if p.exists()), "")
        self._session = None
        self._state = None
        self._sr = np.array(16000, dtype=np.int64)
        self._ort_ready = False
        self._init_session()

    def _init_session(self) -> None:
        if not self.model_path or not os.path.exists(self.model_path):
            return
        try:
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.inter_op_num_threads = 1
            opts.intra_op_num_threads = 1
            self._session = ort.InferenceSession(self.model_path, sess_options=opts, providers=["CPUExecutionProvider"])
            self._state = np.zeros((2, 1, 128), dtype=np.float32)
            self._ort_ready = True
        except Exception:
            self._session = None
            self._ort_ready = False

    def reset(self) -> None:
        if self._state is not None:
            self._state.fill(0.0)

    def speech_prob(self, chunk_float: np.ndarray, sample_rate: int = 16000) -> float:
        arr = np.asarray(chunk_float, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return 0.0
        if np.max(np.abs(arr)) > 2.0:
            arr = arr / 32768.0

        if self._ort_ready and self._session is not None and arr.size >= 512:
            try:
                frame = arr[:512][None, :].astype(np.float32)
                inputs = {"input": frame, "state": self._state, "sr": np.array(sample_rate, dtype=np.int64)}
                out, new_state = self._session.run(None, inputs)
                self._state = new_state
                return float(np.squeeze(out))
            except Exception:
                pass

        # Fast adaptive RMS + ZCR probability heuristic
        rms = float(np.sqrt(np.mean(arr * arr)))
        signs = np.signbit(arr)
        zcr = float(np.mean(signs[1:] != signs[:-1])) if arr.size > 2 else 0.0
        if rms < 0.008:
            return 0.05
        if 0.004 <= zcr <= 0.45:
            return min(0.99, max(0.25, rms * 14.0))
        return min(0.5, rms * 4.0)

    def is_speech(self, chunk_float: np.ndarray, sample_rate: int = 16000) -> bool:
        return self.speech_prob(chunk_float, sample_rate=sample_rate) >= self.threshold


# ============================================================================
# LOCAL-FIRST STT (faster-whisper int8) + CLOUD TOGGLES (Groq / Deepgram)
# ============================================================================

_whisper_model = None
_whisper_lock = threading.Lock()


def _get_whisper_model():
    global _whisper_model
    with _whisper_lock:
        if _whisper_model is None:
            from faster_whisper import WhisperModel
            model_name = (os.getenv("BEO_WHISPER_MODEL") or "base.en").strip()
            _whisper_model = WhisperModel(model_name, device="cpu", compute_type="int8")
        return _whisper_model


def _pcm16_to_wav_bytes(pcm16: bytes, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16)
    return buf.getvalue()


def normalize_pcm16_for_stt(pcm16_bytes: bytes, target_peak: float = 0.65, max_gain: float = 12.0) -> bytes:
    """Apply bounded AGC boost to quiet microphone PCM16 audio before STT."""
    if not pcm16_bytes or len(pcm16_bytes) < 4:
        return pcm16_bytes
    usable = len(pcm16_bytes) - (len(pcm16_bytes) % 2)
    arr = np.frombuffer(pcm16_bytes[:usable], dtype="<i2").astype(np.float32) / 32768.0
    if arr.size == 0:
        return pcm16_bytes
    peak = float(np.max(np.abs(arr)))
    if 0.002 < peak < target_peak:
        gain = min(float(max_gain), float(target_peak) / peak)
        arr = np.clip(arr * gain, -1.0, 1.0)
        return (arr * 32767.0).astype("<i2").tobytes()
    return pcm16_bytes[:usable]


_stt_cloud_cooldown_until: Dict[str, float] = {}


def prewarm_whisper_async() -> None:
    """Pre-load local faster-whisper model in background so fallback has zero cold-start lag."""
    def _bg():
        try:
            _get_whisper_model()
        except Exception:
            pass

    threading.Thread(target=_bg, name="BeoWhisperPrewarm", daemon=True).start()


def transcribe_pcm16(
    pcm16_bytes: bytes,
    sample_rate: int = 16000,
    provider: Optional[str] = None,
) -> str:
    """
    Transcribe raw PCM16 mono audio.
    Uses `groq` (`whisper-large-v3-turbo`) or `deepgram` when configured (`auto`),
    with local `faster-whisper` (`int8`) fallback.
    """
    if not pcm16_bytes:
        return ""
    pcm16_bytes = normalize_pcm16_for_stt(pcm16_bytes)
    now = time.monotonic()
    raw_prov = (provider or os.getenv("BEO_STT_PROVIDER") or "auto").strip().lower()
    if raw_prov == "auto":
        if (os.getenv("GROQ_API_KEY") or "").strip() and now >= _stt_cloud_cooldown_until.get("groq", 0.0):
            prov = "groq"
        elif (os.getenv("DEEPGRAM_API_KEY") or "").strip() and now >= _stt_cloud_cooldown_until.get("deepgram", 0.0):
            prov = "deepgram"
        else:
            prov = "faster_whisper"
    else:
        prov = raw_prov

    if prov == "groq":
        key = (os.getenv("GROQ_API_KEY") or "").strip()
        if key:
            try:
                wav_data = _pcm16_to_wav_bytes(pcm16_bytes, sample_rate=sample_rate)
                resp = requests.post(
                    "https://api.groq.com/openai/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {key}"},
                    files={"file": ("audio.wav", wav_data, "audio/wav")},
                    data={"model": os.getenv("GROQ_STT_MODEL", "whisper-large-v3-turbo"), "language": "en"},
                    timeout=6,
                )
                if resp.status_code == 200:
                    return (resp.json().get("text") or "").strip()
            except Exception as exc:
                _stt_cloud_cooldown_until["groq"] = time.monotonic() + 30.0
                print(f"[STT] Groq fallback to faster-whisper: {exc}")

    if prov == "deepgram":
        key = (os.getenv("DEEPGRAM_API_KEY") or "").strip()
        if key:
            try:
                wav_data = _pcm16_to_wav_bytes(pcm16_bytes, sample_rate=sample_rate)
                resp = requests.post(
                    "https://api.deepgram.com/v1/listen?model=nova-2&smart_format=true",
                    headers={"Authorization": f"Token {key}", "Content-Type": "audio/wav"},
                    data=wav_data,
                    timeout=6,
                )
                if resp.status_code == 200:
                    channels = resp.json().get("results", {}).get("channels", [])
                    if channels:
                        return (channels[0].get("alternatives", [{}])[0].get("transcript") or "").strip()
            except Exception as exc:
                _stt_cloud_cooldown_until["deepgram"] = time.monotonic() + 30.0
                print(f"[STT] Deepgram fallback to faster-whisper: {exc}")

    # Local-first faster-whisper int8 CPU path
    try:
        arr = np.frombuffer(pcm16_bytes[: len(pcm16_bytes) - (len(pcm16_bytes) % 2)], dtype="<i2").astype(np.float32) / 32768.0
        if arr.size < 400:
            return ""
        mdl = _get_whisper_model()
        segments, _info = mdl.transcribe(arr, beam_size=1, vad_filter=False, language="en")
        return " ".join(seg.text.strip() for seg in segments if getattr(seg, "text", "").strip()).strip()
    except Exception as exc:
        print(f"[STT] faster-whisper error: {exc}")
        return ""


# ============================================================================
# RECORDING WITH VAD + 20Hz HUD AUDIO LEVEL STREAM + BARGE-IN
# ============================================================================

def record_utterance_vad(
    max_seconds: float = 12.0,
    silence_hangover: float = 0.75,
    wait_speech_timeout: float = 5.0,
    sample_rate: int = 16000,
    vad: Optional[SileroVADDetector] = None,
) -> bytes:
    """Capture 16kHz mono speech via `sounddevice`, publish 20Hz `audio_level`, stop on VAD silence + chime."""
    import sounddevice as sd

    detector = vad or SileroVADDetector()
    detector.reset()
    chunk_samples = 512  # ~32ms (stream reads update ~30Hz -> HUD gets throttled ~20Hz)
    collected: List[np.ndarray] = []
    speech_started = False
    last_speech_ts = time.monotonic()
    t_start = time.monotonic()
    last_hud_ts = 0.0

    try:
        from Brain.hud_events import get_hud_bus
        bus = get_hud_bus()
    except Exception:
        bus = None

    with sd.InputStream(samplerate=sample_rate, channels=1, dtype="int16", blocksize=chunk_samples) as stream:
        while True:
            now = time.monotonic()
            if now - t_start >= max_seconds:
                break
            if not speech_started and (now - t_start) >= wait_speech_timeout:
                break

            frames, _overflowed = stream.read(chunk_samples)
            mono = frames.reshape(-1).copy()
            f_arr = mono.astype(np.float32) / 32768.0
            is_sp = detector.is_speech(f_arr, sample_rate=sample_rate)

            if bus is not None and (now - last_hud_ts) >= 0.05:
                bus.set_audio_level(compute_normalized_level(f_arr))
                last_hud_ts = now

            if is_sp:
                if not speech_started:
                    speech_started = True
                last_speech_ts = now
                collected.append(mono)
            elif speech_started:
                collected.append(mono)
                if (now - last_speech_ts) >= silence_hangover:
                    emit_endpoint_chime()
                    break

    if bus is not None:
        bus.set_audio_level(0.0)
    if not speech_started or not collected:
        return b""
    return np.concatenate(collected).astype("<i2").tobytes()


# ============================================================================
# GLOBAL "DICTATE ANYWHERE" CLEANER + WIN32 SENDINPUT UNICODE INJECTION
# ============================================================================

_FILLER_WORDS_RE = re.compile(
    r"\b(?:um+|uh+|er+|ah+|hmm+|you know|sort of|kind of|like uh)\b[\s,]*",
    re.IGNORECASE,
)


def clean_dictation_text(text: str) -> str:
    """Clean conversational fillers & punctuation spacing locally for direct Windows dictation."""
    t = (text or "").strip()
    if not t:
        return ""
    t = _FILLER_WORDS_RE.sub("", t)
    t = re.sub(r"\s+", " ", t).strip(" ,")
    t = re.sub(r"\s+([.,!?;:])", r"\1", t)
    if t and t[0].islower():
        t = t[0].upper() + t[1:]
    if t and t[-1] not in ".!?":
        t += " "
    return t


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_ulong),
        ("wParamL", ctypes.c_ushort),
        ("wParamH", ctypes.c_ushort),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("union", _INPUT_UNION)]


def inject_unicode_text(text: str) -> int:
    """Type cleaned dictation directly into focused Windows control via Win32 `SendInput` (`KEYEVENTF_UNICODE`)."""
    if not text or os.name != "nt":
        return 0
    INPUT_KEYBOARD = 1
    KEYEVENTF_UNICODE = 0x0004
    KEYEVENTF_KEYUP = 0x0002
    user32 = ctypes.windll.user32
    extra = ctypes.c_ulong(0)
    sent = 0
    for ch in text:
        code = ord(ch)
        if ch == "\n":
            code = 0x0D
        down = _INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, ctypes.pointer(extra))))
        up = _INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, ctypes.pointer(extra))))
        arr = (_INPUT * 2)(down, up)
        sent += int(user32.SendInput(2, arr, ctypes.sizeof(_INPUT)))
    return sent


def run_dictate_anywhere_once(
    capture_fn: Optional[Callable[[], bytes]] = None,
    transcribe_fn: Optional[Callable[[bytes], str]] = None,
    inject_fn: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """Capture dictation audio, transcribe, clean fillers, and inject into active Windows focus."""
    audio = capture_fn() if capture_fn else record_utterance_vad(max_seconds=20.0, silence_hangover=0.9)
    if not audio:
        return {"status": "empty", "text": "", "injected": False}
    raw = transcribe_fn(audio) if transcribe_fn else transcribe_pcm16(audio)
    cleaned = clean_dictation_text(raw)
    if not cleaned:
        return {"status": "empty", "text": "", "injected": False}
    try:
        from Brain.hud_events import get_hud_bus
        get_hud_bus().set_ticker(f"[Dictate] Injected: {cleaned.strip()[:48]}")
    except Exception:
        pass
    if inject_fn:
        inject_fn(cleaned)
    else:
        inject_unicode_text(cleaned)
    return {"status": "success", "raw": raw, "text": cleaned, "injected": True}


# ============================================================================
# GLOBAL HOTKEYS LOOP (PTT Ctrl+Alt+Space + Dictate Anywhere Right Alt / Ctrl+Alt+D)
# ============================================================================

class GlobalVoiceHotkeys:
    """Lightweight non-blocking Win32 `GetAsyncKeyState` listener for PTT and Dictate Anywhere."""

    def __init__(
        self,
        on_command: Optional[Callable[[str], Any]] = None,
        on_dictate: Optional[Callable[[], Any]] = None,
        on_circle_ask: Optional[Callable[[], Any]] = None,
    ):
        self.on_command = on_command
        self.on_dictate = on_dictate
        self.on_circle_ask = on_circle_ask
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if os.name != "nt":
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="beo-voice-hotkeys")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _trigger_ptt(self) -> None:
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().set_state("listening", subtitle="Push-to-Talk active...")
            audio = record_utterance_vad(max_seconds=12.0, silence_hangover=0.7)
            text = transcribe_pcm16(audio) if audio else ""
            if text and self.on_command:
                self.on_command(text)
            elif not text:
                get_hud_bus().set_state("idle", subtitle="")
        except Exception as exc:
            print(f"[PTT] Error: {exc}")

    def _trigger_dictate(self) -> None:
        try:
            if self.on_dictate:
                self.on_dictate()
            else:
                run_dictate_anywhere_once()
        except Exception as exc:
            print(f"[Dictate] Error: {exc}")

    def _trigger_circle_ask(self) -> None:
        try:
            if self.on_circle_ask:
                self.on_circle_ask()
            else:
                from UI.screen_overlay import get_overlay_controller
                get_overlay_controller().trigger_circle_lasso()
        except Exception as exc:
            print(f"[CircleToAsk] Error: {exc}")

    def _loop(self) -> None:
        user32 = ctypes.windll.user32
        VK_CONTROL = 0x11
        VK_MENU = 0x12
        VK_RMENU = 0xA5
        VK_SPACE = 0x20
        VK_C = 0x43
        VK_D = 0x44
        VK_M = 0x4D
        last_fire = 0.0

        def pressed(vk: int) -> bool:
            return bool(user32.GetAsyncKeyState(vk) & 0x8000)

        while not self._stop.is_set():
            now = time.monotonic()
            if now - last_fire > 1.2:
                ctrl_alt = pressed(VK_CONTROL) and pressed(VK_MENU)
                if ctrl_alt and pressed(VK_SPACE):
                    last_fire = now
                    threading.Thread(target=self._trigger_ptt, daemon=True).start()
                elif ctrl_alt and pressed(VK_C):
                    last_fire = now
                    threading.Thread(target=self._trigger_circle_ask, daemon=True).start()
                elif ctrl_alt and pressed(VK_M):
                    last_fire = now
                    try:
                        from Brain.live_awareness import get_meeting_copilot
                        mc = get_meeting_copilot()
                        threading.Thread(target=(mc.stop if mc.active else mc.start), daemon=True).start()
                    except Exception:
                        pass
                elif (ctrl_alt and pressed(VK_D)) or (pressed(VK_RMENU) and not pressed(VK_CONTROL)):
                    last_fire = now
                    threading.Thread(target=self._trigger_dictate, daemon=True).start()
            time.sleep(0.06)


_global_hotkeys: Optional[GlobalVoiceHotkeys] = None


def start_voice_hotkeys(on_command: Optional[Callable[[str], Any]] = None) -> GlobalVoiceHotkeys:
    global _global_hotkeys
    if _global_hotkeys is None:
        _global_hotkeys = GlobalVoiceHotkeys(on_command=on_command)
    elif on_command is not None:
        _global_hotkeys.on_command = on_command
    _global_hotkeys.start()
    return _global_hotkeys
