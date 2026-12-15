import os
import tempfile
import unittest
import wave
from unittest.mock import patch

import numpy as np

from Brain.hud_events import get_hud_bus
from Brain.intent_engine import IntentResult
from Brain.intent_router import IntentRouter
from Brain.persona import (
    converse_with_beo,
    get_conversation_memory,
    get_workspace_state,
)
from Brain.vision_ar import VisionARService, get_vision_ar
from TextToSpeech import Fast_DF_TTS as tts_mod


class TestRoseVoiceAndConversation(unittest.TestCase):
    def setUp(self):
        get_conversation_memory().clear()
        get_hud_bus().clear_cards()
        get_hud_bus().update_hud(camera_live=False, state="idle")
        ar = get_vision_ar()
        ar.camera_open = False
        ar.active_targets = []
        ar.tracked_boxes = []

    def tearDown(self):
        get_conversation_memory().clear()
        get_hud_bus().clear_cards()
        get_hud_bus().update_hud(camera_live=False, state="idle")
        ar = get_vision_ar()
        ar.camera_open = False
        ar.active_targets = []
        ar.tracked_boxes = []

    def test_01_rose_british_rp_voice_profile_and_lufs_fade_mastering(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BEO_TTS_VOICE", None)
            os.environ.pop("BUDDHA_TTS_VOICE", None)
            os.environ.pop("BEO_TTS_RATE", None)
            os.environ.pop("BUDDHA_TTS_RATE", None)
            os.environ.pop("BEO_TTS_PITCH", None)
            os.environ.pop("BUDDHA_TTS_PITCH", None)

            vp = tts_mod.get_voice_profile_info()
            self.assertEqual(vp["kokoro"]["voice"], "bf_emma")
            self.assertEqual(vp["kokoro"]["secondary_voice"], "bf_isabella")
            self.assertAlmostEqual(vp["kokoro"]["speed"], 0.96, places=2)
            self.assertEqual(vp["edge_tts"]["voice"], "en-GB-SoniaNeural")
            self.assertEqual(vp["edge_tts"]["rate"], "-4%")
            self.assertEqual(vp["edge_tts"]["pitch"], "-2Hz")
            self.assertEqual(vp["elevenlabs"]["voice_id"], "Xb7hH8MSUJpSbSDYk0k2")
            self.assertAlmostEqual(vp["elevenlabs"]["stability"], 0.45, places=2)
            self.assertAlmostEqual(vp["elevenlabs"]["similarity_boost"], 0.80, places=2)
            self.assertAlmostEqual(vp["elevenlabs"]["style"], 0.25, places=2)

        # Edge-tts automatic fallback initializes cleanly when Kokoro weights are absent
        seen_edge = []

        async def _fake_edge(text, out_file, voice, rate="+0%", pitch="+0Hz"):
            seen_edge.append((voice, rate, pitch))
            t = np.linspace(0, 0.2, 4800, endpoint=False, dtype=np.float32)
            pcm = (0.65 * np.sin(2.0 * np.pi * 220.0 * t) * 32767.0).astype("<i2").tobytes()
            wav_tmp = out_file[:-4] + "_raw.wav"
            with wave.open(wav_tmp, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(pcm)
            os.replace(wav_tmp, out_file)
            return True

        # Point raw wav mastering test directly on WAV input
        with tempfile.TemporaryDirectory() as tmp:
            loud_wav = os.path.join(tmp, "loud.wav")
            t = np.linspace(0, 0.25, 6000, endpoint=False, dtype=np.float32)
            pcm = (0.75 * np.sin(2.0 * np.pi * 240.0 * t) * 32767.0).astype("<i2").tobytes()
            with wave.open(loud_wav, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(pcm)
            mastered = tts_mod._master_audio_file(loud_wav, target_lufs=-18.0, fade_ms=15.0)
            with wave.open(mastered, "rb") as wf:
                arr = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
            # Verify 15ms fade-in/out tapers ends near 0 and RMS is normalized down near -18 dBFS (~0.126)
            self.assertLess(abs(float(arr[0])), 0.01)
            self.assertLess(abs(float(arr[-1])), 0.01)
            rms = float(np.sqrt(np.mean(arr * arr)))
            self.assertLess(rms, 0.22)
            self.assertGreater(rms, 0.07)
            if os.path.exists(mastered):
                os.remove(mastered)

        with patch.object(tts_mod, "_generate_audio", side_effect=_fake_edge), \
             patch.dict(os.environ, {"BEO_TTS_PROVIDER": "auto"}, clear=False):
            os.environ.pop("BEO_TTS_VOICE", None)
            out_path = tts_mod._synth_sentence_file("Evening.", "en-GB-SoniaNeural", "-4%", "-2Hz")
            self.assertIsNotNone(out_path)
            self.assertEqual(seen_edge, [("en-GB-SoniaNeural", "-4%", "-2Hz")])
            if out_path and os.path.exists(out_path):
                os.remove(out_path)

    def test_02_multi_turn_conversational_continuity_and_two_beat_camera_flow(self):
        router = IntentRouter()
        captured_prompts = []
        spoken_lines = []

        def _fake_persona_llm(messages, **_kwargs):
            captured_prompts.append(messages)
            last_user = messages[-1]["content"].lower()
            sys_txt = messages[0]["content"]
            if "got something for you" in last_user:
                return "Evening. Go on then—what have you got?"
            if "tool `vision_ar`" in last_user and "open" in last_user:
                return "No 'please'? Fine, go on. Camera's on."
            if "tool `vision_ar`" in last_user and "pumpkin" in last_user and "mouse" not in last_user and "other than" not in last_user:
                return "Boxed."
            if "how do you feel" in last_user or "point at stuff" in last_user:
                self.assertIn("pumpkin", sys_txt)
                self.assertIn('"camera_active": true', sys_txt.lower())
                return "Quietly smug, now that I've got eyes on your pumpkin."
            if "mouse" in last_user:
                return "Both now—the mouse has joined the party."
            if "other than" in last_user:
                return "Done. Just the pumpkin left."
            return "Go on."

        with patch("Brain.persona._call_persona_llm", side_effect=_fake_persona_llm), \
             patch("Brain.intent_router.speak_async", side_effect=lambda s: spoken_lines.append(s)):
            # Turn 1: Natural greeting (never "Not sure what you need")
            with patch.object(
                router.engine,
                "classify",
                return_value=IntentResult("CONVERSATION_ASSISTANT", 0.96, None, {}, None, "llm"),
            ):
                r1 = router.process("Good evening Beo, I've got something for you.")
            self.assertEqual(r1["status"], "success")
            self.assertEqual(r1["response"], "Evening. Go on then—what have you got?")
            self.assertNotIn("Not sure what you need", r1["response"])

            # Turn 2: Open camera -> docks/activates AR + records memory
            r2 = router.process("Open the camera.")
            self.assertTrue(r2["camera_live"])
            self.assertIn("Camera's on", r2["response"])

            # Turn 3: Highlight pumpkin -> Beat 1 filler ("Let me check.") + Beat 2 reaction ("Boxed.")
            r3 = router.process("Highlight the pumpkin.")
            self.assertEqual(r3["targets"], ["pumpkin"])
            self.assertEqual(r3["response"], "Boxed.")
            self.assertIn("Let me check.", spoken_lines)

            # Turn 4: Multi-turn follow-up reacting to the highlight with full workspace + memory awareness
            with patch.object(
                router.engine,
                "classify",
                return_value=IntentResult("UNKNOWN", 0.4, None, {}, "Not sure what you need.", "low"),
            ):
                r4 = router.process("Nice! How do you feel? You can point at stuff now.")
            self.assertIn("pumpkin", r4["response"].lower())
            # Verify rolling history actually contains prior turns passed to the LLM
            history_roles = [m["role"] for m in captured_prompts[-1]]
            self.assertGreaterEqual(history_roles.count("user"), 4)
            self.assertGreaterEqual(history_roles.count("assistant"), 3)

            # Turn 5: Incremental add ("Highlight the mouse as well")
            r5 = router.process("Highlight the mouse as well")
            self.assertEqual(r5["targets"], ["pumpkin", "mouse"])
            self.assertIn("mouse", r5["response"].lower())

            # Turn 6: Selective clear ("Clear everything other than the pumpkin")
            r6 = router.process("Clear everything other than the pumpkin")
            self.assertEqual(r6["targets"], ["pumpkin"])
            self.assertIn("pumpkin", r6["response"].lower())

            ws = get_workspace_state()
            self.assertTrue(ws["camera_active"])
            self.assertEqual(ws["tracked_objects"], ["pumpkin"])

    def test_03_sonianeural_only_no_sapi_and_youtube_google_services(self):
        # 1. SoniaNeural-only TTS never falls back to another voice (e.g. SAPI/Rasalgethi) when provider=edge
        with patch.dict(os.environ, {"BEO_TTS_PROVIDER": "edge", "BEO_TTS_VOICE": "en-GB-SoniaNeural"}, clear=False):
            os.environ.pop("BEO_TTS_ALLOW_SAPI_FALLBACK", None)
            with patch.object(tts_mod, "_generate_audio", return_value=False) as m_edge, \
                 patch.object(tts_mod, "_generate_gemini_rasalgethi_wav") as m_gem:
                res = tts_mod._synth_sentence_file("Testing voice lock.", "en-US-GuyNeural", "-4%", "-2Hz")
                self.assertIsNone(res)
                self.assertEqual(m_edge.call_count, 2)  # 1 retry, no SAPI fallback
                for call in m_edge.call_args_list:
                    self.assertEqual(call.args[2], "en-GB-SoniaNeural")
                m_gem.assert_not_called()

        # 2. YouTube + all Google web services open via fast_path -> open_web / open_gemini
        from Brain.fast_path import try_fast_path
        from DATA.web_data import websites

        for cmd, expected_url in (
            ("open youtube", "https://www.youtube.com"),
            ("open google", "https://www.google.com"),
            ("open gmail", "https://mail.google.com"),
            ("open google drive", "https://drive.google.com"),
            ("open google calendar", "https://calendar.google.com"),
            ("open google docs", "https://docs.google.com"),
            ("open google sheets", "https://sheets.google.com"),
            ("open google maps", "https://maps.google.com"),
            ("open google meet", "https://meet.google.com"),
            ("open google photos", "https://photos.google.com"),
            ("open youtube music", "https://music.youtube.com"),
        ):
            fp = try_fast_path(cmd)
            self.assertIsNotNone(fp, f"Expected fast_path match for {cmd!r}")
            self.assertEqual(fp["result"].tool, "open_web")
            site = fp["result"].params["site_name"]
            self.assertEqual(websites[site], expected_url)

        fp_gem = try_fast_path("open gemini")
        self.assertIsNotNone(fp_gem)
        self.assertEqual(fp_gem["result"].tool, "open_gemini")

        fp_yt_play = try_fast_path("play lofi beats on youtube")
        self.assertIsNotNone(fp_yt_play)
        self.assertEqual(fp_yt_play["result"].tool, "play_music_youtube")

        fp_gmail = try_fast_path("check my email")
        self.assertIsNotNone(fp_gmail)
        self.assertEqual(fp_gmail["result"].tool, "gmail_check_unread")

        fp_cal = try_fast_path("check calendar")
        self.assertIsNotNone(fp_cal)
        self.assertEqual(fp_cal["result"].tool, "calendar_today")

        # 3. Verify open_web opens mocked browser URL cleanly
        opened = []
        with patch("webbrowser.open", side_effect=lambda u: opened.append(u) or True):
            from Tools.Simple_Automations.Web_open import open_web
            open_web("youtube")
            open_web("gmail")
            open_web("google drive")
        self.assertEqual(opened, ["https://www.youtube.com", "https://mail.google.com", "https://drive.google.com"])
