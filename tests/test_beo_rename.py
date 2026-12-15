"""Unit & integration tests for renaming Buddha -> Beo (BEO)."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import speech_recognition as sr

import beo_config
import buddha_config
import shared_state
from Brain.email_flow import EmailDraftFlow, EmailFlowStep
from Brain.fast_path import strip_fillers, try_fast_path
from Brain.guards import get_loop_guard
from Brain.intent_router import IntentRouter
from Brain.policy import get_approval_manager, get_policy_state
from SpeechToText.speech_buffer import BufferState, SpeechBuffer
from SpeechToText.wake_word_detector import WakeWordDetector
import typed_cli


class BeoRenameTests(unittest.TestCase):
    def setUp(self):
        get_policy_state().clear_all()
        get_approval_manager().reset()
        get_loop_guard().clear()
        shared_state.clear_tts_stop()

    def tearDown(self):
        shared_state.clear_tts_stop()

    def test_01_config_identity_and_buddha_config_shim(self):
        self.assertEqual(beo_config.ASSISTANT_NAME, "BEO")
        self.assertEqual(beo_config.WAKE_WORD, "hey beo")
        self.assertEqual(beo_config.ADDRESS_AS, "Abhinav")

        # Legacy buddha_config shim re-exports beo_config symbols cleanly
        self.assertEqual(buddha_config.ASSISTANT_NAME, beo_config.ASSISTANT_NAME)
        self.assertEqual(buddha_config.WAKE_WORD, beo_config.WAKE_WORD)
        self.assertEqual(buddha_config.WAKE_PHRASES, beo_config.WAKE_PHRASES)
        self.assertEqual(buddha_config.STOP_PHRASES, beo_config.STOP_PHRASES)
        self.assertIs(buddha_config.ORB_STATE_COLORS, beo_config.ORB_STATE_COLORS)

        # BEO_NAME takes priority over BUDDHA_NAME; BUDDHA_NAME still works as fallback
        env_both = os.environ.copy()
        env_both["BEO_NAME"] = "BEO_CUSTOM"
        env_both["BUDDHA_NAME"] = "LEGACY_NAME"
        out_both = subprocess.check_output(
            [sys.executable, "-c", "import beo_config; print(beo_config.ASSISTANT_NAME)"],
            cwd=str(ROOT_DIR),
            env=env_both,
            text=True,
        ).strip()
        self.assertEqual(out_both, "BEO_CUSTOM")

        env_fb = os.environ.copy()
        env_fb.pop("BEO_NAME", None)
        env_fb["BUDDHA_NAME"] = "LEGACY_FALLBACK"
        out_fb = subprocess.check_output(
            [sys.executable, "-c", "import beo_config; print(beo_config.ASSISTANT_NAME)"],
            cwd=str(ROOT_DIR),
            env=env_fb,
            text=True,
        ).strip()
        self.assertEqual(out_fb, "LEGACY_FALLBACK")

    def test_02_wake_variants_and_bio_bayou_prefix_guard(self):
        rec = MagicMock(spec=sr.Recognizer)
        det = WakeWordDetector(rec)

        accepted_cases = [
            ("Hey Beo what time is it", "what time is it"),
            ("HAY BAYO open chrome", "open chrome"),
            ("hi beyo check battery", "check battery"),
            ("ok baio local ip", "local ip"),
            ("B O play music", "play music"),
            ("Be O pause music", "pause music"),
            ("bee oh weather", "weather"),
            ("bey oh show outbox", "show outbox"),
            ("Hey Bio what time is it", "what time is it"),
            ("hi bio check battery", "check battery"),
            ("ok bayou play music", "play music"),
            ("hay bayou weather", "weather"),
            ("beo", ""),
            ("HEY BIO", ""),
        ]
        for spoken, expected_cmd in accepted_cases:
            ok, _ = det._is_wake_word(spoken)
            self.assertTrue(ok, f"Expected wake match for: {spoken!r}")
            self.assertEqual(
                det._extract_command_from_wake(spoken),
                expected_cmd,
                f"Unexpected extracted command for: {spoken!r}",
            )

        rejected_cases = [
            "bio",
            "bayou",
            "biology class is at 9",
            "bio homework today",
            "study bayou ecosystems",
            "biography of someone",
        ]
        for spoken in rejected_cases:
            ok, _ = det._is_wake_word(spoken)
            self.assertFalse(ok, f"Should NOT wake on: {spoken!r}")

    def test_03_stop_phrases_and_bio_stop_guard(self):
        buf = SpeechBuffer()
        buf.start_immediate_execution("long running request")
        self.assertEqual(buf.state, BufferState.EXECUTING)

        for cmd in (
            "beo stop",
            "hey beo stop",
            "beo cancel",
            "HAY BAYO STOP",
            "hi bio stop",
            "ok bayou stop",
            "ok beyo cancel",
            "bee oh stop",
            "b o stop",
        ):
            self.assertTrue(buf.is_stop_command(cmd), f"Expected STOP for: {cmd!r}")

        for non_stop in (
            "bio stop",
            "biology stop talking",
            "bayou stop",
            "hey beo what time is it",
            "hi bio open chrome",
        ):
            self.assertFalse(buf.is_stop_command(non_stop), f"Should NOT stop on: {non_stop!r}")

    def test_04_shims_and_launcher_backwards_compatibility(self):
        import UI.beo_ui as beo_ui
        import UI.buddha_ui as buddha_ui
        import UI.jarvis_ui as jarvis_ui
        import Beo
        import Buddha

        self.assertIs(buddha_ui.BeoWindow, beo_ui.BeoWindow)
        self.assertIs(buddha_ui.BuddhaWindow, beo_ui.BeoWindow)
        self.assertIs(jarvis_ui.JarvisWindow, beo_ui.BeoWindow)
        self.assertIs(jarvis_ui.start_jarvis_ui, beo_ui.start_beo_ui)
        self.assertIs(Buddha.beo, Beo.beo)
        self.assertIs(Buddha.start_beo_threads, Beo.start_beo_threads)
        self.assertIs(shared_state.set_buddha_state, shared_state.set_beo_state)
        self.assertIs(shared_state.ui_buddha_message, shared_state.ui_beo_message)

    def test_05_typed_e2e_time_stop_email_draft_and_music(self):
        # 1. "hey beo what time is it" -> fast path, zero LLM
        self.assertEqual(strip_fillers("hey beo what time is it"), "what time is it")
        self.assertIsNotNone(try_fast_path("hey beo what time is it"))
        with patch("Brain.intent_engine.IntentEngine.classify", side_effect=AssertionError("LLM must not run")):
            res_time = typed_cli.run_typed_command("hey beo what time is it", no_tts=True)
        self.assertEqual(res_time.get("status"), "success")
        self.assertTrue(res_time.get("response"))

        # 2. "hey beo stop" -> stops via typed_cli
        res_stop = typed_cli.run_typed_command("hey beo stop", no_tts=True)
        self.assertEqual(res_stop.get("status"), "stopped")
        self.assertEqual(res_stop.get("intent"), "STOP")

        # 3. Email draft flow still works end-to-end and "beo stop" cancels it
        mock_client = MagicMock()
        mock_client.create_draft.return_value = {"status": "success", "data": {"draftId": "d_beo_1"}}
        with patch("Brain.email_flow.get_google_client", return_value=mock_client), \
             patch("Brain.email_flow.cloud_generate_text", return_value="Hello,\n\nQuick Beo check.\n\nRegards,\nAbhinav"):
            flow = EmailDraftFlow()
            flow._interactive_dialogs = False
            flow.handle_turn("draft an email")
            flow.handle_turn("alex@example.com")
            flow.handle_turn("Weekly status")
            flow.handle_turn("Quick Beo check")
            flow.handle_turn("short")
            flow.handle_turn("no")
            res_draft = flow.handle_turn("yes")
            self.assertEqual(flow.step, EmailFlowStep.REVIEWING)
            self.assertTrue(res_draft.get("draft_saved"))
            cancel_res = flow.handle_turn("beo stop")
            self.assertEqual(flow.step, EmailFlowStep.IDLE)
            self.assertEqual(cancel_res.get("status"), "success")
            self.assertIn("cancelled", (cancel_res.get("response") or "").lower())

        # 4. Music command routes cleanly without calling LLM
        router = IntentRouter()
        with patch.object(router.engine, "classify", side_effect=AssertionError("LLM must not run")), \
             patch.object(router.registry, "execute", return_value={"success": True, "song": "Rehbarra"}) as mock_exec, \
             patch("Brain.intent_router.speak_async"):
            res_music = router.process("hey beo play my favorite song")
        self.assertEqual(res_music.get("status"), "success")
        mock_exec.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
