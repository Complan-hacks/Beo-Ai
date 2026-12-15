import io
import os
import tempfile
import unittest
import wave
from unittest.mock import patch

import numpy as np

from SpeechToText.voice_pipeline import (
    SileroVADDetector,
    clean_dictation_text,
    compute_normalized_level,
    pick_latency_filler,
    run_dictate_anywhere_once,
    transcribe_pcm16,
)
from TextToSpeech.Fast_DF_TTS import _sample_wav_rms_chunks, strip_markdown_for_speech


class TestPhaseC1VoicePipeline(unittest.TestCase):
    def test_vad_and_audio_level_normalization(self):
        silence = np.zeros(512, dtype=np.float32)
        speech = (0.15 * np.sin(np.linspace(0, 20 * np.pi, 512))).astype(np.float32)

        vad = SileroVADDetector(model_path="__nonexistent__")
        self.assertFalse(vad.is_speech(silence))
        self.assertTrue(vad.is_speech(speech))
        self.assertEqual(compute_normalized_level(silence), 0.0)
        self.assertGreater(compute_normalized_level(speech), 0.1)

    def test_dictate_anywhere_cleans_fillers_and_injects(self):
        raw = "um hey team, uh we should ship this, you know today"
        cleaned = clean_dictation_text(raw)
        self.assertNotIn("um ", cleaned.lower())
        self.assertNotIn("uh ", cleaned.lower())
        self.assertNotIn("you know", cleaned.lower())
        self.assertTrue(cleaned[0].isupper())

        injected_capture = []
        res = run_dictate_anywhere_once(
            capture_fn=lambda: b"\x01\x02" * 800,
            transcribe_fn=lambda _b: "um check E:\\Jarvis\\buddha",
            inject_fn=lambda txt: injected_capture.append(txt),
        )
        self.assertEqual(res["status"], "success")
        self.assertEqual(len(injected_capture), 1)
        self.assertIn("Check", injected_capture[0])

    def test_stt_provider_toggle_and_tts_markdown_strip_wav_rms(self):
        class FakeResp:
            status_code = 200
            def json(self):
                return {"text": "open chrome and play music"}

        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test_fake_12345"}, clear=False):
            with patch("SpeechToText.voice_pipeline.requests.post", return_value=FakeResp()):
                out = transcribe_pcm16(b"\x01\x00" * 1000, provider="groq")
                self.assertEqual(out, "open chrome and play music")

        self.assertEqual(strip_markdown_for_speech("**Hello** `[code](https://x.com)`"), "Hello code")
        self.assertIn(pick_latency_filler("check my inbox"), ("Let me check.", "One sec.", "On it.", "Checking that now."))

        with tempfile.TemporaryDirectory() as tmp:
            wav_path = os.path.join(tmp, "sample.wav")
            t = np.linspace(0, 0.2, 4800)
            pcm = (np.sin(2 * np.pi * 440 * t) * 12000).astype("<i2").tobytes()
            with wave.open(wav_path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(pcm)
            levels = _sample_wav_rms_chunks(wav_path, chunk_ms=50)
            self.assertEqual(len(levels), 4)
            self.assertTrue(all(0.0 < lv <= 1.0 for lv in levels))


if __name__ == "__main__":
    unittest.main()
