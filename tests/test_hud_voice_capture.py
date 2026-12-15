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
