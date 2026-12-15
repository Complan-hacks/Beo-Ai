import base64
import unittest
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

from Brain.hud_events import get_hud_bus
from SpeechToText.SpeechToText_python import (
    HudVoiceListener,
    resample_to_16k,
    resolve_windows_input_device,
)
from SpeechToText.wake_word_detector import WakeWordDetector
from hud_server import _BrowserMicBridge, app
import speech_recognition as sr


class TestHudVoiceCapture(unittest.TestCase):
    def setUp(self):
        get_hud_bus().update_hud(state="idle", audio_level=0.0, mic_active=False, backend_mic_active=False)

    def tearDown(self):
        get_hud_bus().update_hud(state="idle", audio_level=0.0, mic_active=False, backend_mic_active=False)

    def test_01_windows_input_device_and_resampling_fallback(self):
        dev = resolve_windows_input_device()
        if dev is not None:
            self.assertIn("name", dev)
            self.assertIn("default_samplerate", dev)
            self.assertGreater(dev["default_samplerate"], 0)

        # Verify 48kHz -> 16kHz resampling without crash
        t = np.linspace(0, 0.1, 4800, endpoint=False, dtype=np.float32)
        sine_48k = 0.25 * np.sin(2.0 * np.pi * 440.0 * t)
        out_16k = resample_to_16k(sine_48k, src_rate=48000, dst_rate=16000)
        self.assertEqual(out_16k.dtype, np.float32)
        self.assertAlmostEqual(out_16k.size, 1600, delta=4)

    def test_02_hello_beo_wake_word_and_orb_state_audio_level(self):
        det = WakeWordDetector(sr.Recognizer())
        ok, _ = det._is_wake_word("hello beo")
        self.assertTrue(ok)
        ok_cmd, _ = det._is_wake_word("hello beo what time is it")
        self.assertTrue(ok_cmd)
        self.assertEqual(det._extract_command_from_wake("hello beo what time is it"), "what time is it")

        # Streaming audio_level emits orb_state telemetry cleanly over /ws
        client = TestClient(app)
        with client.websocket_connect("/ws") as ws:
            snap = ws.receive_json()
            self.assertEqual(snap["type"], "snapshot")
            get_hud_bus().set_audio_level(0.62)
            ev = ws.receive_json()
            self.assertEqual(ev["type"], "orb_state")
            self.assertAlmostEqual(ev["audio_level"], 0.62, places=2)

    def test_03_voice_toggle_and_browser_mic_bridge(self):
        client = TestClient(app)
        r_on = client.post("/api/voice/toggle", json={"active": True})
        self.assertEqual(r_on.status_code, 200)
        self.assertTrue(r_on.json()["mic_active"])

        r_off = client.post("/api/voice/toggle", json={"active": False})
        self.assertEqual(r_off.status_code, 200)
        self.assertFalse(r_off.json()["mic_active"])

        # Browser mic bridge dispatches bare wake word / command cleanly
        heard = []
        listener = HudVoiceListener(on_command=lambda txt: heard.append(txt))
        listener._dispatch_transcription("hello beo")
        self.assertEqual(heard, [])
        listener._dispatch_transcription("what time is it")
        self.assertEqual(heard, ["what time is it"])

        # Validate PCM16 chunk ingestion via _BrowserMicBridge doesn't raise
        bridge = _BrowserMicBridge()
        pcm = (np.ones(800, dtype=np.int16) * 2400).tobytes()
        b64 = base64.b64encode(pcm).decode("ascii")
        res = bridge.process_chunk(b64, sample_rate=16000)
        self.assertIsNone(res)
        self.assertTrue(bridge._speech_started)

    def test_04_hud_direct_voice_followup_and_whisper_wake_variants(self):
        det = WakeWordDetector(sr.Recognizer())
        for phrase, expected_cmd in (
            ("Hey, Bio. What time is it?", "What time is it?"),
            ("Hey, Beau, open Chrome", "open Chrome"),
            ("Okay, Beo, check weather", "check weather"),
        ):
            ok, _ = det._is_wake_word(phrase)
            self.assertTrue(ok, f"Expected wake match for {phrase!r}")
            self.assertEqual(det._extract_command_from_wake(phrase), expected_cmd)

        heard = []
        listener = HudVoiceListener(on_command=lambda txt: heard.append(txt))
        get_hud_bus().update_hud(mic_active=True)
        # Ambient Whisper hallucination is ignored when no follow-up is active
        listener._dispatch_transcription("but.")
        self.assertEqual(heard, [])
        # Real voice command in active HUD dispatches without requiring wake word
        listener._dispatch_transcription("what time is it")
        self.assertEqual(heard, ["what time is it"])

        # Active follow-up flow (e.g., EmailFlow) receives even short spoken replies
        from Brain.email_flow import get_email_flow
        ef = get_email_flow()
        ef.reset()
        try:
            ef.handle_turn("send an email to abhinavabhilash4")
            self.assertTrue(ef.is_active())
            listener._dispatch_transcription("project update")
            self.assertEqual(heard[-1], "project update")
        finally:
            ef.reset()

    def test_05_quiet_mic_agc_and_browser_bridge_preroll_dispatch(self):
        from SpeechToText.voice_pipeline import normalize_pcm16_for_stt

        # Quiet 16kHz PCM16 (~0.01 peak) should be boosted cleanly without clipping
        t = np.linspace(0, 0.5, 8000, endpoint=False, dtype=np.float32)
        quiet = (0.01 * np.sin(2.0 * np.pi * 300.0 * t) * 32767.0).astype("<i2").tobytes()
        boosted = np.frombuffer(normalize_pcm16_for_stt(quiet), dtype="<i2").astype(np.float32) / 32768.0
        self.assertGreater(float(np.max(np.abs(boosted))), 0.1)
        self.assertLessEqual(float(np.max(np.abs(boosted))), 1.0)

        # _BrowserMicBridge captures pre-roll + quiet speech (rms ~0.006) + endpoint and dispatches command
        bridge = _BrowserMicBridge()
        dispatched = []
        pre = base64.b64encode((np.ones(800, dtype="<i2") * 30).tobytes()).decode("ascii")
        speech = base64.b64encode((np.sin(2.0 * np.pi * 220.0 * np.linspace(0, 0.05, 800, endpoint=False)) * 800).astype("<i2").tobytes()).decode("ascii")
        silence = base64.b64encode(np.zeros(800, dtype="<i2").tobytes()).decode("ascii")

        with (
            patch("SpeechToText.SpeechToText_python._transcribe_with_fallback", return_value="what time is it") as m_tx,
            patch("hud_server._execute_command_sync", side_effect=lambda txt: dispatched.append(txt) or {"status": "success"}) as m_exec,
        ):
            from SpeechToText.SpeechToText_python import get_hud_voice_listener
            listener = get_hud_voice_listener()
            listener._paused = False
            bridge.process_chunk(pre, sample_rate=16000)
            bridge.process_chunk(speech, sample_rate=16000)
            self.assertTrue(bridge._speech_started)
            self.assertGreaterEqual(len(bridge._chunks), 2)
            # Simulate 0.9s elapsed before silence chunk arrives
            bridge._last_speech_ts -= 0.95
            out = bridge.process_chunk(silence, sample_rate=16000)
            self.assertEqual(out, "what time is it")
            self.assertTrue(m_tx.called)
            import time
            for _ in range(25):
                if dispatched:
                    break
                time.sleep(0.02)
            self.assertTrue(m_exec.called)
        self.assertEqual(dispatched, ["what time is it"])
