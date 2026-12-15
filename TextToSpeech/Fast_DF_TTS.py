"""
Fast Text-to-Speech using Edge TTS with async generation
Optimized for minimal latency - no subprocess overhead
Integrated with Adaptive Volume Control for BUDDHA
Supports mid-speech interruption via pygame mixer.
"""
import os
import sys
import asyncio
import base64
import re
import tempfile
import threading
import time as _time
import wave
from typing import Any, Callable, Dict, List, Optional, Sequence
import edge_tts
import requests
from dotenv import load_dotenv

load_dotenv()

try:
    from playsound import playsound
    _PLAYSOUND_AVAILABLE = True
except ImportError:
    _PLAYSOUND_AVAILABLE = False

# pygame mixer for interruptible playback
try:
    import pygame
    if not pygame.mixer.get_init():
        pygame.mixer.init()
    _PYGAME_AVAILABLE = True
except Exception:
    _PYGAME_AVAILABLE = False

# Add parent directory for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared_state import set_speaking, is_tts_stop_requested, clear_tts_stop

# Thread lock to prevent multiple audio playing at once
_speak_lock = threading.Lock()

# Reuse event loop for better performance
_loop = None

# Adaptive volume control - lazy loaded
_adaptive_volume = None


def _get_adaptive_volume():
    """Lazy-load adaptive volume controller to avoid circular imports."""
    global _adaptive_volume
    if _adaptive_volume is None:
        try:
            from Laptop_Controls.adaptive_volume import get_adaptive_volume
            _adaptive_volume = get_adaptive_volume()
            print("[TTS] Adaptive volume control loaded")
        except Exception as e:
            print(f"[TTS] Adaptive volume unavailable: {e}")
    return _adaptive_volume


def _get_loop():
    """Get or create event loop"""
    global _loop
    if _loop is None or _loop.is_closed():
        _loop = asyncio.new_event_loop()
    return _loop


_edge_offline_until = 0.0


async def _generate_audio(text: str, output_file: str, voice: str, rate: str = "+0%", pitch: str = "+0Hz") -> bool:
    """Generate audio file using Edge TTS async API directly."""
    global _edge_offline_until
    try:
        communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
        await communicate.save(output_file)
        return True
    except Exception as e:
        if "getaddrinfo" in str(e).lower() or "connect" in str(e).lower():
            _edge_offline_until = _time.monotonic() + 30.0
        print(f"[TTS] Generation error: {e}")
        return False


def _emit_hud_audio_level(level: float) -> None:
    try:
        from Brain.hud_events import get_hud_bus
        get_hud_bus().set_audio_level(level)
    except Exception:
        pass


def _sample_wav_rms_chunks(filepath: str, chunk_ms: int = 50) -> List[float]:
    try:
        if not filepath.lower().endswith(".wav"):
            return []
        import numpy as np
        with wave.open(filepath, "rb") as wf:
            sr = wf.getframerate() or 24000
            ch = wf.getnchannels() or 1
            raw = wf.readframes(wf.getnframes())
        arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        if ch > 1:
            arr = arr[::ch]
        step = max(1, int(sr * (chunk_ms / 1000.0)))
        levels = []
        for i in range(0, arr.size, step):
            seg = arr[i : i + step]
            rms = float(np.sqrt(np.mean(seg * seg)))
            levels.append(round(max(0.0, min(1.0, rms * 4.5)), 3))
        return levels
    except Exception:
        return []


def strip_markdown_for_speech(text: str) -> str:
    """Clean markdown/code symbols so Beo never reads asterisks, backticks, or headers aloud."""
    t = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text or "")
    t = re.sub(r"[`*_>#~]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _play_interruptible(filepath: str):
    """
    Play an audio file with support for mid-play interruption and ~20Hz HUD audio_level.

    Uses pygame.mixer (preferred) which supports .stop().
    Falls back to playsound if pygame is unavailable.
    Checks is_tts_stop_requested() every 50 ms (20Hz) during playback.
    """
    if _PYGAME_AVAILABLE:
        try:
            levels = _sample_wav_rms_chunks(filepath, chunk_ms=50)
            pygame.mixer.music.load(filepath)
            pygame.mixer.music.play()

            idx = 0
            while pygame.mixer.music.get_busy():
                if is_tts_stop_requested():
                    pygame.mixer.music.stop()
                    clear_tts_stop()
                    _emit_hud_audio_level(0.0)
                    print("[TTS] Audio stopped (interrupt)")
                    return
                if levels:
                    lvl = levels[min(idx, len(levels) - 1)]
                else:
                    lvl = 0.28 + 0.18 * ((idx % 4) / 3.0)
                _emit_hud_audio_level(lvl)
                idx += 1
                _time.sleep(0.05)
            _emit_hud_audio_level(0.0)
            return
        except Exception as e:
            _emit_hud_audio_level(0.0)
            print(f"[TTS] pygame play error: {e}, falling back to playsound")

    # Fallback: playsound (blocking, not interruptible)
    if _PLAYSOUND_AVAILABLE:
        playsound(filepath)
    else:
        print("[TTS] No audio backend available")


DEFAULT_GEMINI_VOICE = "Rasalgethi"
DEFAULT_KOKORO_VOICE = "bf_emma"
SECONDARY_KOKORO_VOICE = "bf_isabella"
DEFAULT_KOKORO_SPEED = 0.96
DEFAULT_EDGE_FALLBACK_VOICE = "en-GB-SoniaNeural"
DEFAULT_TTS_RATE = "-4%"
DEFAULT_TTS_PITCH = "-2Hz"
DEFAULT_ELEVENLABS_VOICE = "Xb7hH8MSUJpSbSDYk0k2"  # Alice (British RP female)
SECONDARY_ELEVENLABS_VOICE = "XB0fDUnXU5powFXDhCwa"  # Charlotte
CANDIDATE_EDGE_VOICES = [
    "en-GB-SoniaNeural",
    "en-GB-RyanNeural",
    "en-GB-ThomasNeural",
    "en-US-GuyNeural",
    "en-IN-PrabhatNeural",
]


def get_tts_voice() -> str:
    val = (os.getenv("BEO_TTS_VOICE") or os.getenv("BUDDHA_TTS_VOICE") or DEFAULT_EDGE_FALLBACK_VOICE).strip()
    return val or DEFAULT_EDGE_FALLBACK_VOICE


def get_tts_rate() -> str:
    val = (os.getenv("BEO_TTS_RATE") or os.getenv("BUDDHA_TTS_RATE") or DEFAULT_TTS_RATE).strip()
    return val or DEFAULT_TTS_RATE


def get_tts_pitch() -> str:
    val = (os.getenv("BEO_TTS_PITCH") or os.getenv("BUDDHA_TTS_PITCH") or DEFAULT_TTS_PITCH).strip()
    return val or DEFAULT_TTS_PITCH


def get_voice_profile_info() -> Dict[str, Any]:
    """Return active Rose British RP female TTS chain metadata."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    kokoro_onnx_path = os.getenv("BEO_KOKORO_MODEL", os.path.join(root, "DATA", "models", "kokoro-v0_19.onnx"))
    kokoro_voices_path = os.getenv("BEO_KOKORO_VOICES", os.path.join(root, "DATA", "models", "voices.bin"))
    kokoro_ready = False
    try:
        import importlib.util
        kokoro_ready = bool(
            importlib.util.find_spec("kokoro_onnx")
            and os.path.exists(kokoro_onnx_path)
            and os.path.exists(kokoro_voices_path)
        )
    except Exception:
        kokoro_ready = False
    return {
        "profile": "rose_british_rp_female",
        "kokoro": {
            "ready": kokoro_ready,
            "voice": DEFAULT_KOKORO_VOICE,
            "secondary_voice": SECONDARY_KOKORO_VOICE,
            "speed": DEFAULT_KOKORO_SPEED,
        },
        "edge_tts": {
            "voice": get_tts_voice(),
            "rate": get_tts_rate(),
            "pitch": get_tts_pitch(),
        },
        "elevenlabs": {
            "voice_id": (os.getenv("ELEVENLABS_VOICE_ID") or DEFAULT_ELEVENLABS_VOICE).strip(),
            "secondary_voice_id": SECONDARY_ELEVENLABS_VOICE,
            "stability": 0.45,
            "similarity_boost": 0.80,
            "style": 0.25,
        },
        "mastering": {"target_lufs": -18.0, "fade_ms": 15.0},
    }


def get_narration_pause() -> float:
    try:
        raw = os.getenv("BEO_TTS_NARRATION_PAUSE") or os.getenv("BUDDHA_TTS_NARRATION_PAUSE") or "0.25"
        return max(0.05, min(2.0, float(raw)))
    except Exception:
        return 0.25


def split_sentences(text: str) -> List[str]:
    """Split text cleanly into sentences so TTS can start on the first sentence immediately."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", cleaned) if p.strip()]
    return parts or [cleaned]


def is_tts_busy() -> bool:
    """Return True if TTS is generating or playing audio."""
    try:
        from shared_state import get_speaking
        return get_speaking() or _speak_lock.locked()
    except Exception:
        return _speak_lock.locked()


def _generate_gemini_rasalgethi_wav(text: str, output_wav: str, voice_name: str = DEFAULT_GEMINI_VOICE) -> bool:
    """Generate British English (en-GB) Rasalgethi speech via Gemini TTS into a WAV file."""
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key or api_key == "YOUR_GEMINI_API_KEY_HERE":
        return False
    try:
        resp = requests.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-preview-tts:generateContent",
            params={"key": api_key},
            json={
                "contents": [
                    {
                        "parts": [
                            {
                                "text": (
                                    "Speak the following naturally in a refined British English (en-GB) accent: "
                                    + text
                                )
                            }
                        ]
                    }
                ],
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {
                            "prebuiltVoiceConfig": {"voiceName": voice_name}
                        }
                    },
                },
            },
            timeout=15,
        )
        if resp.status_code != 200:
            return False
        parts = (resp.json().get("candidates") or [{}])[0].get("content", {}).get("parts") or []
        inline = next((p.get("inlineData") for p in parts if isinstance(p, dict) and p.get("inlineData")), None)
        if not inline or not inline.get("data"):
            return False
        pcm = base64.b64decode(inline["data"])
        mime = inline.get("mimeType", "")
        rate = 24000
        if "rate=" in mime:
            try:
                rate = int(mime.split("rate=")[1].split(";")[0].strip())
            except Exception:
                rate = 24000
        with wave.open(output_wav, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(pcm)
        return os.path.exists(output_wav) and os.path.getsize(output_wav) > 44
    except Exception as e:
        print(f"[TTS] Gemini Rasalgethi error, falling back to Edge en-GB: {e}")
        return False


def _master_audio_file(filepath: str, target_lufs: float = -18.0, fade_ms: float = 15.0) -> str:
    """
    Normalize synthesized TTS audio to desk-companion loudness (-18 LUFS / soft headroom)
    with smooth 15ms cosine fade-in/fade-out and emit a 16-bit mono WAV.
    Falls back cleanly to `filepath` if decoding fails.
    """
    if not filepath or not os.path.exists(filepath):
        return filepath
    try:
        import numpy as np

        samples: Optional[np.ndarray] = None
        sr = 24000

        if filepath.lower().endswith(".wav"):
            with wave.open(filepath, "rb") as wf:
                sr = wf.getframerate() or 24000
                ch = wf.getnchannels() or 1
                raw = wf.readframes(wf.getnframes())
            arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
            if ch > 1:
                arr = arr.reshape(-1, ch).mean(axis=1)
            samples = arr
        else:
            try:
                import av
                chunks = []
                with av.open(filepath) as container:
                    stream = container.streams.audio[0]
                    sr = int(stream.sample_rate or 24000)
                    resampler = av.AudioResampler(format="flt", layout="mono", rate=sr)
                    for frame in container.decode(stream):
                        for rf in resampler.resample(frame):
                            chunks.append(rf.to_ndarray().reshape(-1))
                    for rf in resampler.resample(None):
                        chunks.append(rf.to_ndarray().reshape(-1))
                if chunks:
                    samples = np.concatenate(chunks).astype(np.float32)
            except Exception:
                samples = None

        if samples is None or samples.size < 32:
            return filepath

        # Measure active loudness (-18 LUFS approximation using voiced-energy RMS)
        abs_s = np.abs(samples)
        active = samples[abs_s > 0.005]
        ref_rms = float(np.sqrt(np.mean(active * active))) if active.size > 16 else float(np.sqrt(np.mean(samples * samples)))
        if ref_rms > 1e-6:
            target_rms = float(10.0 ** (float(target_lufs) / 20.0))  # -18 dB ~= 0.1259
            gain = min(4.0, max(0.25, target_rms / ref_rms))
            samples = samples * gain

        # Soft peak limiter keeping comfortable desk-companion headroom
        peak = float(np.max(np.abs(samples)))
        if peak > 0.82:
            samples = np.tanh(samples * (0.82 / peak) * 1.15) * 0.82

        # Smooth 15ms raised-cosine fade-in & fade-out
        fade_len = min(samples.size // 3, max(1, int(round(sr * (fade_ms / 1000.0)))))
        if fade_len > 1:
            t = np.linspace(0.0, np.pi * 0.5, fade_len, dtype=np.float32)
            fade_in = np.sin(t) ** 2
            fade_out = fade_in[::-1]
            samples[:fade_len] *= fade_in
            samples[-fade_len:] *= fade_out

        pcm16 = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as outw:
            out_path = outw.name
        with wave.open(out_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm16)
        try:
            if out_path != filepath and os.path.exists(filepath):
                os.remove(filepath)
        except Exception:
            pass
        return out_path
    except Exception:
        return filepath


def _synth_sentence_file(text: str, voice: str, rate: str, pitch: str) -> Optional[str]:
    """
    Synthesize a single sentence using prioritized British RP Female (Rose) chain:
    1. ElevenLabs cloud option (Alice / Charlotte, stability=0.45, similarity_boost=0.80, style=0.25)
    2. Local neural default: kokoro-onnx (bf_emma / bf_isabella at speed=0.96)
    3. Zero-GPU neural fallback: edge-tts (en-GB-SoniaNeural, rate=-4%, pitch=-2Hz)
    4. Offline Windows SAPI fallback (last resort when completely offline without Kokoro)
    Mastered to -18 LUFS with 15ms fade-in/fade-out.
    """
    clean_text = strip_markdown_for_speech(text)
    if not clean_text:
        return None
    provider = (os.getenv("BEO_TTS_PROVIDER") or "auto").strip().lower()

    # Cloud Option: ElevenLabs (Alice / Charlotte with Rose tuning)
    el_key = (os.getenv("ELEVENLABS_API_KEY") or "").strip()
    if provider == "elevenlabs" or (provider == "auto" and os.getenv("BEO_PREFER_ELEVENLABS") == "1" and el_key):
        el_voice = (os.getenv("ELEVENLABS_VOICE_ID") or DEFAULT_ELEVENLABS_VOICE).strip()
        if el_key:
            for vid in (el_voice, SECONDARY_ELEVENLABS_VOICE):
                try:
                    r = requests.post(
                        f"https://api.elevenlabs.io/v1/text-to-speech/{vid}",
                        headers={"xi-api-key": el_key, "Content-Type": "application/json"},
                        json={
                            "text": clean_text,
                            "model_id": "eleven_turbo_v2_5",
                            "voice_settings": {
                                "stability": 0.45,
                                "similarity_boost": 0.80,
                                "style": 0.25,
                                "use_speaker_boost": True,
                            },
                        },
                        timeout=12,
                    )
                    if r.status_code == 200 and r.content:
                        with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tmpf:
                            tmpf.write(r.content)
                            return _master_audio_file(tmpf.name)
                except Exception:
                    continue

    # 1. Local Neural Default: kokoro-onnx (bf_emma -> bf_isabella @ speed=0.96)
    if provider in ("auto", "kokoro"):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        kokoro_onnx_path = os.getenv("BEO_KOKORO_MODEL", os.path.join(root, "DATA", "models", "kokoro-v0_19.onnx"))
        kokoro_voices_path = os.getenv("BEO_KOKORO_VOICES", os.path.join(root, "DATA", "models", "voices.bin"))
        if os.path.exists(kokoro_onnx_path) and os.path.exists(kokoro_voices_path):
            try:
                from kokoro_onnx import Kokoro  # type: ignore
                import numpy as np

                kokoro = Kokoro(kokoro_onnx_path, kokoro_voices_path)
                pref_k = (os.getenv("BEO_KOKORO_VOICE") or DEFAULT_KOKORO_VOICE).strip()
                k_samples = None
                k_sr = 24000
                for kv in (pref_k, DEFAULT_KOKORO_VOICE, SECONDARY_KOKORO_VOICE):
                    try:
                        k_samples, k_sr = kokoro.create(clean_text, voice=kv, speed=DEFAULT_KOKORO_SPEED, lang="en-gb")
                        if k_samples is not None and len(k_samples) > 0:
                            break
                    except Exception:
                        continue
                if k_samples is not None and len(k_samples) > 0:
                    pcm = (np.clip(k_samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                    with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tmpw:
                        tmp_wav = tmpw.name
                    with wave.open(tmp_wav, "wb") as wf:
                        wf.setnchannels(1)
                        wf.setsampwidth(2)
                        wf.setframerate(k_sr)
                        wf.writeframes(pcm)
                    return _master_audio_file(tmp_wav)
            except Exception:
                pass

    # Optional Gemini TTS ONLY if explicitly configured via voice='Rasalgethi' or BEO_TTS_PROVIDER='gemini'
    if provider == "gemini" or (provider != "edge" and (voice or "").strip().lower() == "rasalgethi"):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tmpw:
            wav_file = tmpw.name
        if _generate_gemini_rasalgethi_wav(clean_text, wav_file, DEFAULT_GEMINI_VOICE):
            return _master_audio_file(wav_file)
        if os.path.exists(wav_file):
            try:
                os.remove(wav_file)
            except Exception:
                pass

    # 2. Zero-GPU Neural Fallback: edge-tts (en-GB-SoniaNeural, rate=-4%, pitch=-2Hz)
    with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tmpfile:
        output_file = tmpfile.name

    edge_voice = (
        DEFAULT_EDGE_FALLBACK_VOICE
        if (provider in ("edge", "edge_tts") or not voice or voice.strip().lower() == "rasalgethi")
        else voice.strip()
    )
    edge_rate = rate or DEFAULT_TTS_RATE
    edge_pitch = pitch or DEFAULT_TTS_PITCH

    success = False
    attempts = 2 if provider in ("edge", "edge_tts") else 1
    if provider in ("edge", "edge_tts") or _time.monotonic() >= _edge_offline_until:
        for attempt in range(attempts):
            loop = asyncio.new_event_loop()
            try:
                success = loop.run_until_complete(
                    asyncio.wait_for(
                        _generate_audio(clean_text, output_file, edge_voice, rate=edge_rate, pitch=edge_pitch),
                        timeout=8.0,
                    )
                )
            except Exception:
                success = False
            finally:
                loop.close()
            if success and os.path.exists(output_file) and os.path.getsize(output_file) > 0:
                break
            if attempt + 1 < attempts:
                _time.sleep(0.15)

    if success and os.path.exists(output_file) and os.path.getsize(output_file) > 0:
        return _master_audio_file(output_file)

    # 3. Last-resort offline Windows SAPI fallback (disabled when locked to Edge SoniaNeural only)
    allow_sapi = os.getenv("BEO_TTS_ALLOW_SAPI_FALLBACK", "0" if provider in ("edge", "edge_tts") else "1") == "1"
    if os.name == "nt" and allow_sapi:
        try:
            import win32com.client  # type: ignore
            wav_file = output_file[:-4] + ".wav"
            stream = win32com.client.Dispatch("SAPI.SpFileStream")
            stream.Open(wav_file, 3)
            sp = win32com.client.Dispatch("SAPI.SpVoice")
            sp.AudioOutputStream = stream
            sp.Speak(clean_text)
            stream.Close()
            if os.path.exists(wav_file) and os.path.getsize(wav_file) > 44:
                try:
                    os.remove(output_file)
                except Exception:
                    pass
                return _master_audio_file(wav_file)
        except Exception:
            pass

    if os.path.exists(output_file):
        try:
            os.remove(output_file)
        except Exception:
            pass
    return None


def speak(
    text: str,
    voice: Optional[str] = None,
    rate: Optional[str] = None,
    pitch: Optional[str] = None,
    pause_between: Optional[float] = None,
) -> None:
    """
    Fast streaming text-to-speech function.
    Reads BUDDHA_TTS_VOICE / BUDDHA_TTS_RATE / BUDDHA_TTS_PITCH from .env,
    starts playback on the first sentence immediately while pipelining the next
    sentence, and leaves a short pause between spoken sentences.
    """
    if not text or not text.strip():
        return

    # Check TTS stop flag — skip entirely if stop was requested
    if is_tts_stop_requested():
        clear_tts_stop()
        print("[TTS] Skipped - stop requested")
        return

    # Only one speak at a time - skip if already speaking
    if not _speak_lock.acquire(blocking=False):
        print("[TTS] Skipped - already speaking")
        return

    chosen_voice = (voice or get_tts_voice()).strip()
    chosen_rate = (rate or get_tts_rate()).strip()
    chosen_pitch = (pitch or get_tts_pitch()).strip()
    sentence_pause = get_narration_pause() if pause_between is None else max(0.0, float(pause_between))
    sentences = split_sentences(text)

    temp_files: List[str] = []
    avc = _get_adaptive_volume()

    try:
        if avc:
            try:
                if not avc._is_ducked:
                    avc.on_wake_word()
                vol_info = avc.prepare_for_speech()
                print(
                    f"[TTS] Volume adjusted: {vol_info.get('case', '?')} | "
                    f"orig={vol_info.get('original_volume')}% -> target={vol_info.get('target_volume')}%"
                )
            except Exception as e:
                print(f"[TTS] Volume adjust failed (continuing): {e}")

        next_future: Optional[Tuple[threading.Thread, List[Optional[str]]]] = None

        def _spawn_synth(s_text: str):
            box: List[Optional[str]] = [None]
            def _worker():
                box[0] = _synth_sentence_file(s_text, chosen_voice, chosen_rate, chosen_pitch)
            t = threading.Thread(target=_worker, daemon=True)
            t.start()
            return (t, box)

        for idx, sent in enumerate(sentences):
            if is_tts_stop_requested():
                clear_tts_stop()
                break

            if next_future is not None:
                th, box = next_future
                th.join()
                audio_path = box[0]
                next_future = None
            else:
                audio_path = _synth_sentence_file(sent, chosen_voice, chosen_rate, chosen_pitch)

            if idx + 1 < len(sentences) and not is_tts_stop_requested():
                next_future = _spawn_synth(sentences[idx + 1])

            if audio_path:
                temp_files.append(audio_path)
                print(f"[TTS] Speaking ({chosen_voice}): {sent[:45]}...")
                t_tts0 = _time.perf_counter()
                set_speaking(True)
                try:
                    _play_interruptible(audio_path)
                finally:
                    set_speaking(False)
                    try:
                        from Brain.router import get_latency_tracker
                        lt = get_latency_tracker()
                        lt.record("tts", (_time.perf_counter() - t_tts0) * 1000.0)
                        if idx == len(sentences) - 1:
                            lt.commit_turn()
                    except Exception:
                        pass

                if idx + 1 < len(sentences) and sentence_pause > 0 and not is_tts_stop_requested():
                    _time.sleep(sentence_pause)
            else:
                print("[TTS] No audio generated")

        if next_future is not None:
            th, box = next_future
            th.join()
            if box[0]:
                temp_files.append(box[0])
        print("[TTS] Done speaking")

    except Exception as e:
        print(f"[TTS] Error: {e}")

    finally:
        if avc:
            try:
                avc.restore_after_speech()
            except Exception:
                try:
                    avc._audio._reset_all_app_volumes()
                except Exception:
                    pass
                try:
                    if avc._original_volume is not None:
                        avc._audio.set_volume(avc._original_volume)
                except Exception:
                    pass
                avc._is_adjusted = False
                avc._is_ducked = False
                avc._ducked_originals = {}
                avc._original_volume = None
                avc._adjustment_count = 0

        _speak_lock.release()
        for fpath in temp_files:
            if fpath and os.path.exists(fpath):
                try:
                    os.remove(fpath)
                except Exception:
                    pass


def speak_narration_lines(
    lines: Sequence[str],
    pause_sec: Optional[float] = None,
    voice: Optional[str] = None,
) -> List[str]:
    """Speak separate short narrated lines in order with a short pause between lines."""
    pause = get_narration_pause() if pause_sec is None else max(0.0, float(pause_sec))
    spoken: List[str] = []
    cleaned = [str(ln).strip() for ln in (lines or []) if str(ln).strip()]
    for idx, line in enumerate(cleaned):
        if is_tts_stop_requested():
            clear_tts_stop()
            break
        speak(line, voice=voice)
        spoken.append(line)
        if idx + 1 < len(cleaned) and pause > 0:
            _time.sleep(pause)
    return spoken


def run_voice_test(
    sample_text: Optional[str] = None,
    speak_fn: Optional[Callable[[str, str], Any]] = None,
) -> Dict[str, Any]:
    """Speak one short sample line in each candidate Edge voice plus current .env voice."""
    current = get_tts_voice()
    voices = list(CANDIDATE_EDGE_VOICES)
    if current and current not in voices:
        voices.append(current)

    speaker = speak_fn or (lambda txt, v: speak(txt, voice=v))
    spoken_lines: List[str] = []
    for v in voices:
        if is_tts_stop_requested():
            clear_tts_stop()
            break
        line = sample_text or f"Voice check on {v}."
        speaker(line, v)
        spoken_lines.append(f"{v}: {line}")

    return {
        "status": "success",
        "voices": voices,
        "lines": spoken_lines,
        "response": f"Tested {len(voices)} voices: {', '.join(voices)}.",
    }


if __name__ == "__main__":
    x = input("Enter text: ")
    speak(x)