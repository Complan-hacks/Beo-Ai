"""
Speech-to-Text module with Smart Speech Buffer & Interrupt Control.
WAKE WORD ACTIVATED - Say "hey beo" to start listening.
Executes commands INSTANTLY after wake word — no buffering delay.
Monitors for 4 seconds during execution; new speech cancels + re-executes.

States:
  LISTENING  - Waiting for "hey beo" wake word
  EXECUTING  - Command running, monitoring mic for interrupts (4 s window)

"beo stop" at any time -> force-stops everything.
"""
import math
import speech_recognition as sr
from colorama import init, Fore
import time
import os
import threading
from typing import Any, Callable, Dict, List, Optional
import numpy as np

# Import TTS and shared state
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from beo_config import ASSISTANT_NAME, WAKE_WORD, STOP_PHRASES
from shared_state import (
    get_speaking, show_voice_popup, hide_voice_popup,
    update_voice_text, set_voice_popup_status, show_idle_voice_popup,
)

# Import wake word detector
from SpeechToText.wake_word_detector import WakeWordDetector

# Import speech buffer
from SpeechToText.speech_buffer import (
    get_speech_buffer, BufferState,
    INTERRUPT_LISTEN_TIMEOUT, SILENCE_TIMEOUT,
)

init(autoreset=True)


# ============================================================================
# RAW SPEECH LISTENER (no wake word required)
# ============================================================================

def _listen_raw(recognizer, timeout=4.0, phrase_time_limit=12.0):
    """
    Listen for any speech without requiring a wake word.

    Returns:
        str:             Transcribed text
        SILENCE_TIMEOUT: No speech started within ``timeout`` seconds
        None:            Heard audio but could not transcribe
    """
    with sr.Microphone() as source:
        try:
            audio = recognizer.listen(
                source,
                timeout=timeout,
                phrase_time_limit=phrase_time_limit,
            )
        except sr.WaitTimeoutError:
            return SILENCE_TIMEOUT

    try:
        text = recognizer.recognize_google(audio).lower().strip()
        return text if text else None
    except sr.UnknownValueError:
        return None
    except sr.RequestError as e:
        print(Fore.RED + f"[STT] API error: {e}")
        return None


# ============================================================================
# MAIN LISTEN LOOP
# ============================================================================

def listen():
    """
    Voice command listener with instant execution and 4-second interrupt
    monitor.

    Flow:
      1. LISTENING   → Wait for wake word + command
      2.             → Execute immediately (write to input.txt)
      3. EXECUTING   → Monitor mic for 4 s windows
         - New speech  → cancel current, merge texts, re-execute
         - Stop phrase → cancel everything, return to LISTENING
         - Silence     → keep monitoring until execution finishes
    """

    recognizer = sr.Recognizer()

    # Speed-optimized settings (preserved from original)
    recognizer.energy_threshold = 300
    recognizer.dynamic_energy_threshold = False
    recognizer.pause_threshold = 0.5
    recognizer.phrase_threshold = 0.1
    recognizer.non_speaking_duration = 0.3

    print(Fore.YELLOW + f"{ASSISTANT_NAME} Ready! (Instant Execution mode)")
    print(Fore.CYAN + f"Say '{WAKE_WORD}' to wake me up...")
    print(Fore.CYAN + f"Say '{STOP_PHRASES[0]}' at any time to cancel\n")

    dev_info = resolve_windows_input_device()
    if dev_info:
        print(Fore.GREEN + f"[Mic] Boot device: #{dev_info['index']} '{dev_info['name']}' ({dev_info['hostapi']}, {dev_info['default_samplerate']}Hz)")

    # Quick microphone calibration
    with sr.Microphone() as source:
        recognizer.adjust_for_ambient_noise(source, duration=0.5)
        print(Fore.GREEN + "[OK] Microphone ready\n")

    # Initialize components
    detector = WakeWordDetector(recognizer)
    buffer = get_speech_buffer()

    # Resolve path to input.txt once
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    input_file = os.path.join(base_dir, "input.txt")

    while True:
        try:
            # Skip listening while TTS is speaking or still generating audio
            try:
                from TextToSpeech.Fast_DF_TTS import is_tts_busy
                tts_busy = get_speaking() or is_tts_busy()
            except Exception:
                tts_busy = get_speaking()

            if tts_busy:
                try:
                    from SpeechToText.voiceprint import is_barge_in_enabled, should_trigger_barge_in
                    if is_barge_in_enabled():
                        with sr.Microphone(sample_rate=16000) as _bi_src:
                            _bi_audio = recognizer.listen(_bi_src, timeout=0.25, phrase_time_limit=0.45)
                        if should_trigger_barge_in(_bi_audio.get_raw_data(convert_rate=16000, convert_width=2)):
                            from TextToSpeech.Fast_DF_TTS import request_tts_stop
                            from Brain.hud_events import get_hud_bus
                            print(Fore.YELLOW + "[Barge-In] Speech detected -> stopping TTS")
                            request_tts_stop()
                            get_hud_bus().emit_sfx("endpoint")
                            continue
                except Exception:
                    pass
                time.sleep(0.1)
                continue

            # Check whether guided email flow or song-favorite prompt is active
            flow_active = False
            ef = None
            active_followup = None
            followup_label = "Answer"
            try:
                from Brain.email_flow import get_email_flow
                ef = get_email_flow()
                flow_active = ef.is_active()
                if flow_active:
                    active_followup = ef
                    followup_label = "Email Answer"
            except Exception:
                ef = None

            if active_followup is None:
                try:
                    from Tools.Simple_Automations.favorite_songs import get_favorite_prompt
                    fpm = get_favorite_prompt()
                    if fpm.is_active():
                        active_followup = fpm
                        followup_label = "Favorite Answer"
                except Exception:
                    pass

            if active_followup is None:
                try:
                    from Brain.policy import get_approval_manager
                    am = get_approval_manager()
                    if am.is_active():
                        active_followup = am
                        followup_label = "Approval Answer"
                except Exception:
                    pass

            if active_followup is None:
                try:
                    from Brain.outbox import get_outbox
                    ob = get_outbox()
                    if ob.is_followup_active():
                        active_followup = ob
                        followup_label = "Outbox Answer"
                except Exception:
                    pass

            if active_followup is None:
                try:
                    from Brain.background_tasks import get_plan_gate
                    pg = get_plan_gate()
                    if pg.is_active():
                        active_followup = pg
                        followup_label = "Plan Answer"
                except Exception:
                    pass

            state = buffer.state

            # ────────────────────────────────────────────────────────
            # STATE 1: LISTENING — active follow-up (20s no-wake-word) OR wake word
            # ────────────────────────────────────────────────────────
            if state == BufferState.LISTENING:
                remaining_win = (
                    active_followup.ensure_post_tts_window(20.0)
                    if active_followup is not None
                    else None
                )
                if remaining_win is not None and active_followup is not None:
                    show_voice_popup()
                    set_voice_popup_status(f"Listening ({int(remaining_win)}s)...")
                    raw_ans = _listen_raw(
                        recognizer,
                        timeout=remaining_win,
                        phrase_time_limit=15.0,
                    )

                    if get_speaking():
                        continue
                    if raw_ans is SILENCE_TIMEOUT or not raw_ans:
                        continue

                    if active_followup.is_echo_of_question(raw_ans):
                        print(Fore.YELLOW + f"[FollowUp] Ignored echo: '{raw_ans}'")
                        continue

                    is_w, _ = detector._is_wake_word(raw_ans)
                    if is_w:
                        stripped = detector._extract_command_from_wake(raw_ans)
                        raw_ans = stripped or raw_ans

                    if buffer.is_stop_command(raw_ans):
                        print(Fore.RED + "[STOP] Stop command detected")
                        buffer.force_stop()
                        hide_voice_popup()
                        show_idle_voice_popup()
                        continue

                    print(Fore.MAGENTA + f"{followup_label}: {raw_ans}")
                    buffer.start_immediate_execution(raw_ans)
                    with open(input_file, "w") as f:
                        f.write(raw_ans)
                    update_voice_text(raw_ans)
                    set_voice_popup_status("Processing...")
                    continue

                t_stt0 = time.perf_counter()
                command = detector.get_command()

                if not command:
                    continue

                try:
                    from Brain.router import get_latency_tracker
                    get_latency_tracker().record("stt", (time.perf_counter() - t_stt0) * 1000.0)
                except Exception:
                    pass

                # Skip if TTS started speaking while we were collecting
                if get_speaking():
                    print(Fore.YELLOW + "[SKIP] Ignored (TTS speaking)")
                    continue

                # Check for stop command as the initial command
                if buffer.is_stop_command(command):
                    print(Fore.RED + "[STOP] Stop command detected")
                    buffer.force_stop()
                    hide_voice_popup()
                    show_idle_voice_popup()
                    continue

                # ── INSTANT EXECUTION — no buffering delay ──
                print(Fore.MAGENTA + f"Command: {command}")
                buffer.start_immediate_execution(command)

                with open(input_file, "w") as f:
                    f.write(command)

                update_voice_text(command)
                set_voice_popup_status("Processing...")
                print(Fore.GREEN + "[OK] Command sent for execution")

            # ────────────────────────────────────────────────────────
            # STATE 2: EXECUTING — monitor for interrupts (4 s window)
            # ────────────────────────────────────────────────────────
            elif state == BufferState.EXECUTING:
                # Check if execution already completed
                if buffer.execution_done.is_set():
                    show_idle_voice_popup()
                    continue

                # During active email flow, do NOT merge interrupt speech; just wait cleanly
                if flow_active:
                    time.sleep(0.1)
                    continue

                # Listen for interruptions (4 s timeout)
                result = _listen_raw(
                    recognizer,
                    timeout=INTERRUPT_LISTEN_TIMEOUT,
                    phrase_time_limit=12.0,
                )

                # Re-check if execution completed during listen
                if buffer.execution_done.is_set():
                    show_idle_voice_popup()
                    continue

                if result is SILENCE_TIMEOUT or result is None:
                    # Silence or unintelligible — keep monitoring
                    continue

                # ── Got speech during execution ──
                if buffer.is_stop_command(result):
                    # HIGHEST PRIORITY: force stop everything
                    print(Fore.RED + "[STOP] Stop during execution!")
                    buffer.force_stop()
                    set_voice_popup_status("Stopped")
                    time.sleep(0.5)
                    hide_voice_popup()
                    show_idle_voice_popup()
                else:
                    # New speech → cancel current execution, queue re-execute
                    print(
                        Fore.YELLOW
                        + f"[Interrupt] New speech during execution: '{result}'"
                    )
                    buffer.interrupt_execution(result)
                    show_voice_popup()
                    update_voice_text(buffer.accumulated_text)
                    set_voice_popup_status("Re-processing...")

        except KeyboardInterrupt:
            print(Fore.YELLOW + f"\n[{ASSISTANT_NAME}] Speech recognition stopped")
            break
        except Exception as e:
            print(Fore.RED + f"[ERROR] {e}")
            continue


# ============================================================================
# LEGACY (backward compatibility)
# ============================================================================
def listen_once() -> str:
    """
    Listen for a single command without wake word (for testing/direct use).
    
    Returns:
        Transcribed command string
    """
    recognizer = sr.Recognizer()
    recognizer.energy_threshold = 300
    recognizer.pause_threshold = 0.5
    
    with sr.Microphone() as source:
        print(Fore.GREEN + "Listening (direct mode)...")
        try:
            audio = recognizer.listen(source, timeout=5, phrase_time_limit=5)
            text = recognizer.recognize_google(audio).lower().strip()
            return text
        except:
            return ""


def listen_once_pcm16(max_seconds: float = 12.0, silence_hangover: float = 0.75) -> bytes:
    """Record 16kHz mono PCM16 audio using Silero/energy VAD via voice_pipeline."""
    from SpeechToText.voice_pipeline import record_utterance_vad
    return record_utterance_vad(max_seconds=max_seconds, silence_hangover=silence_hangover)


# ============================================================================
# WINDOWS DEVICE QUERY, RESAMPLING & NON-BLOCKING HUD VOICE LISTENER
# ============================================================================

def resolve_windows_input_device() -> Optional[Dict[str, Any]]:
    """
    Query sounddevice for the active default Windows WASAPI/MME input device (`kind='input'`).
    Returns device metadata dict or None if unavailable.
    """
    try:
        import sounddevice as sd
    except Exception as exc:
        print(Fore.YELLOW + f"[Mic] sounddevice unavailable: {exc}")
        return None

    try:
        hostapis = list(sd.query_hostapis() or [])
        devices = list(sd.query_devices() or [])
    except Exception as exc:
        print(Fore.YELLOW + f"[Mic] Failed to query audio devices: {exc}")
        return None

    def _hostapi_name(dev: Dict[str, Any]) -> str:
        idx = int(dev.get("hostapi", 0) or 0)
        if 0 <= idx < len(hostapis):
            return str(hostapis[idx].get("name") or "")
        return ""

    chosen_idx: Optional[int] = None
    chosen_dev: Optional[Dict[str, Any]] = None

    # 1. Explicit default input device via sounddevice.query_devices(kind='input')
    try:
        d = sd.query_devices(kind="input")
        if d and int(d.get("max_input_channels", 0)) > 0:
            default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else sd.default.device
            if isinstance(default_in, int) and 0 <= default_in < len(devices):
                chosen_idx = default_in
            else:
                name = str(d.get("name") or "")
                chosen_idx = next((i for i, dev in enumerate(devices) if dev.get("name") == name and int(dev.get("max_input_channels", 0)) > 0), 0)
            chosen_dev = dict(d)
    except Exception:
        pass

    # 2. Fallback: prefer Windows WASAPI, then MME, then any input device
    if chosen_dev is None:
        preferred_apis = ("Windows WASAPI", "MME", "Windows DirectSound", "")
        for api_pref in preferred_apis:
            for idx, dev in enumerate(devices):
                if int(dev.get("max_input_channels", 0)) <= 0:
                    continue
                hname = _hostapi_name(dev)
                if api_pref and api_pref.lower() not in hname.lower():
                    continue
                chosen_idx = idx
                chosen_dev = dict(dev)
                break
            if chosen_dev is not None:
                break

    if chosen_dev is None or chosen_idx is None:
        return None

    sr_default = int(float(chosen_dev.get("default_samplerate") or 16000))
    return {
        "index": int(chosen_idx),
        "name": str(chosen_dev.get("name") or "Default Input"),
        "hostapi": _hostapi_name(chosen_dev) or "Windows Audio",
        "default_samplerate": sr_default if sr_default > 0 else 16000,
        "channels": max(1, int(chosen_dev.get("max_input_channels") or 1)),
    }


def resample_to_16k(samples: np.ndarray, src_rate: int, dst_rate: int = 16000) -> np.ndarray:
    """
    Resample mono PCM16/float32 audio cleanly from native device sample rate to 16kHz float32 [-1.0, 1.0].
    Uses scipy.signal.resample_poly when installed, with numpy linear interpolation fallback.
    """
    arr = np.asarray(samples, dtype=np.float32)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=1).astype(np.float32)
    else:
        arr = arr.reshape(-1)
    if arr.size == 0:
        return np.zeros(0, dtype=np.float32)
    if np.max(np.abs(arr)) > 2.0:
        arr = arr / 32768.0

    src = int(src_rate or dst_rate)
    if src <= 0 or src == dst_rate:
        return arr.astype(np.float32, copy=False)

    try:
        from scipy.signal import resample_poly
        g = math.gcd(src, dst_rate)
        up = dst_rate // g
        down = src // g
        return resample_poly(arr, up, down).astype(np.float32)
    except Exception:
        out_len = max(1, int(round(arr.size * (float(dst_rate) / float(src)))))
        x_old = np.linspace(0.0, 1.0, num=arr.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=False)
        return np.interp(x_new, x_old, arr).astype(np.float32)


def _transcribe_with_fallback(pcm16_bytes: bytes, sample_rate: int = 16000) -> str:
    """Transcribe 16kHz PCM16 via local/cloud voice_pipeline with Google STT fallback."""
    if not pcm16_bytes:
        return ""
    text = ""
    try:
        from SpeechToText.voice_pipeline import transcribe_pcm16
        text = (transcribe_pcm16(pcm16_bytes, sample_rate=sample_rate) or "").strip()
    except Exception:
        text = ""
    if text:
        return text
    if os.getenv("BEO_GOOGLE_STT_FALLBACK", "1") != "0":
        try:
            rec = sr.Recognizer()
            audio = sr.AudioData(pcm16_bytes, sample_rate, 2)
            text = (rec.recognize_google(audio) or "").strip()
        except Exception:
            pass
    return text


class HudVoiceListener:
    """
    Non-blocking background mic capture loop for hud_server.py.
    - Auto-resolves Windows WASAPI/MME input device & resamples native rate -> 16kHz.
    - Streams ~20Hz normalized `audio_level` over WebSocket (`orb_state`) on speech.
    - Detects utterances via Silero/energy VAD, chimes, transcribes, and dispatches commands.
    """

    def __init__(self, on_command: Optional[Callable[[str], Any]] = None) -> None:
        self.on_command = on_command
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._paused = False
        self._direct_armed_until = 0.0
        self.device_info: Optional[Dict[str, Any]] = None
        self.active = False

    def start(self) -> Optional[Dict[str, Any]]:
        if self._thread and self._thread.is_alive():
            return self.device_info
        self.device_info = resolve_windows_input_device()
        if self.device_info:
            print(
                Fore.GREEN
                + f"[Mic] Active input device #{self.device_info['index']}: "
                f"'{self.device_info['name']}' ({self.device_info['hostapi']}, "
                f"{self.device_info['default_samplerate']}Hz)"
            )
        else:
            print(Fore.YELLOW + "[Mic] No local Windows input device found; awaiting browser mic bridge.")
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="BeoHudVoiceListener", daemon=True)
        self._thread.start()
        return self.device_info

    def stop(self) -> None:
        self._stop.set()
        self.active = False
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().update_hud(backend_mic_active=False, mic_active=False)
            get_hud_bus().set_audio_level(0.0)
        except Exception:
            pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def set_paused(self, paused: bool, arm_direct_sec: float = 10.0) -> bool:
        self._paused = bool(paused)
        if not self._paused and arm_direct_sec > 0:
            self._direct_armed_until = time.monotonic() + float(arm_direct_sec)
        try:
            from Brain.hud_events import get_hud_bus
            bus = get_hud_bus()
            bus.update_hud(mic_active=(not self._paused) and self.active)
            if self._paused:
                bus.set_audio_level(0.0)
                bus.set_state("idle", subtitle="")
            else:
                bus.set_state("listening", subtitle="Listening...")
        except Exception:
            pass
        return not self._paused

    def is_paused(self) -> bool:
        return self._paused

    def arm_direct_window(self, seconds: float = 10.0) -> None:
        self._direct_armed_until = time.monotonic() + float(seconds)

    def _dispatch_transcription(self, text: str) -> None:
        raw = (text or "").strip()
        if not raw:
            return
        try:
            from Brain.hud_events import get_hud_bus
            bus = get_hud_bus()
        except Exception:
            bus = None

        try:
            from SpeechToText.speech_buffer import get_speech_buffer
            buf = get_speech_buffer()
            if buf.is_stop_command(raw):
                buf.force_stop()
                if bus:
                    bus.set_state("idle", subtitle="Stopped.")
                return
        except Exception:
            pass

        det = WakeWordDetector(sr.Recognizer())
        is_wake, _conf = det._is_wake_word(raw)
        now = time.monotonic()
        if is_wake:
            cmd = det._extract_command_from_wake(raw)
            if not cmd:
                self._direct_armed_until = now + 10.0
                if bus:
                    bus.set_state("listening", subtitle="Listening...")
                    bus.set_ticker(f"WAKE: {raw[:48]}")
                return
            raw_cmd = cmd
        elif now <= self._direct_armed_until:
            raw_cmd = raw
            self._direct_armed_until = 0.0
        else:
            if bus:
                bus.set_subtitle(raw)
                bus.set_state("idle")
            return

        if bus:
            bus.set_ticker(f"VOICE: {raw_cmd[:64]}")
        if self.on_command:
            threading.Thread(target=self.on_command, args=(raw_cmd,), daemon=True).start()

    def _open_stream(self):
        import sounddevice as sd
        if not self.device_info:
            return None, 16000
        dev_idx = self.device_info["index"]
        native_sr = int(self.device_info.get("default_samplerate") or 16000)
        candidates = []
        for r in (native_sr, 16000, 48000, 44100):
            if r and r not in candidates:
                candidates.append(r)
        for rate in candidates:
            try:
                block = max(256, int(round(rate * 0.05)))  # ~50ms = 20Hz
                stream = sd.InputStream(
                    device=dev_idx,
                    samplerate=rate,
                    channels=1,
                    dtype="float32",
                    blocksize=block,
                )
                stream.start()
                return stream, rate
            except Exception as exc:
                print(Fore.YELLOW + f"[Mic] Open stream {rate}Hz failed ({exc}); trying fallback...")
        return None, 16000

    def _run_loop(self) -> None:
        from Brain.hud_events import get_hud_bus
        from SpeechToText.voice_pipeline import SileroVADDetector, compute_normalized_level, emit_endpoint_chime

        bus = get_hud_bus()
        stream, active_sr = self._open_stream()
        if stream is None:
            self.active = False
            bus.update_hud(backend_mic_active=False, mic_active=False)
            return

        self.active = True
        bus.update_hud(backend_mic_active=True, mic_active=not self._paused)
        vad = SileroVADDetector()
        block = max(256, int(round(active_sr * 0.05)))
        speech_chunks: List[np.ndarray] = []
        speech_started = False
        last_speech_ts = 0.0
        last_hud_ts = 0.0
        zero_sent = True

        try:
            while not self._stop.is_set():
                if self._paused:
                    time.sleep(0.08)
                    continue

                try:
                    tts_busy = bool(get_speaking())
                    if not tts_busy:
                        from TextToSpeech.Fast_DF_TTS import is_tts_busy
                        tts_busy = bool(is_tts_busy())
                except Exception:
                    tts_busy = False

                try:
                    frames, _ = stream.read(block)
                except Exception:
                    time.sleep(0.05)
                    continue

                if tts_busy:
                    if not zero_sent:
                        bus.set_audio_level(0.0)
                        zero_sent = True
                    continue

                mono_16k = resample_to_16k(frames, active_sr, 16000)
                if mono_16k.size == 0:
                    continue

                level = compute_normalized_level(mono_16k)
                is_sp = vad.is_speech(mono_16k[:512] if mono_16k.size >= 512 else mono_16k, sample_rate=16000)
                now = time.monotonic()

                if is_sp or level >= 0.04:
                    if (now - last_hud_ts) >= 0.048:
                        if not speech_started:
                            bus.set_state("listening", subtitle="Listening...")
                        bus.set_audio_level(level)
                        last_hud_ts = now
                        zero_sent = False

                    if not speech_started:
                        speech_started = True
                    last_speech_ts = now
                    pcm_i16 = np.clip(mono_16k * 32767.0, -32768.0, 32767.0).astype("<i2")
                    speech_chunks.append(pcm_i16)

                    # Cap single utterance at 12 seconds
                    if len(speech_chunks) * 0.05 >= 12.0:
                        raw_pcm = np.concatenate(speech_chunks).tobytes()
                        speech_chunks.clear()
                        speech_started = False
                        emit_endpoint_chime()
                        bus.set_audio_level(0.0)
                        zero_sent = True
                        txt = _transcribe_with_fallback(raw_pcm, 16000)
                        self._dispatch_transcription(txt)
                elif speech_started:
                    pcm_i16 = np.clip(mono_16k * 32767.0, -32768.0, 32767.0).astype("<i2")
                    speech_chunks.append(pcm_i16)
                    if (now - last_hud_ts) >= 0.048:
                        bus.set_audio_level(level)
                        last_hud_ts = now
                    if (now - last_speech_ts) >= 0.72:
                        raw_pcm = np.concatenate(speech_chunks).tobytes()
                        speech_chunks.clear()
                        speech_started = False
                        emit_endpoint_chime()
                        bus.set_audio_level(0.0)
                        zero_sent = True
                        txt = _transcribe_with_fallback(raw_pcm, 16000)
                        self._dispatch_transcription(txt)
                elif not zero_sent:
                    bus.set_audio_level(0.0)
                    zero_sent = True
        finally:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
            self.active = False
            bus.update_hud(backend_mic_active=False, mic_active=False)
            bus.set_audio_level(0.0)


_hud_voice_listener: Optional[HudVoiceListener] = None
_hud_voice_lock = threading.Lock()


def get_hud_voice_listener(on_command: Optional[Callable[[str], Any]] = None) -> HudVoiceListener:
    global _hud_voice_listener
    with _hud_voice_lock:
        if _hud_voice_listener is None:
            _hud_voice_listener = HudVoiceListener(on_command=on_command)
        elif on_command is not None:
            _hud_voice_listener.on_command = on_command
        return _hud_voice_listener


def start_hud_voice_listener(on_command: Optional[Callable[[str], Any]] = None) -> HudVoiceListener:
    listener = get_hud_voice_listener(on_command=on_command)
    listener.start()
    return listener


if __name__ == "__main__":
    listen()