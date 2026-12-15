import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import Brain.outbox as ob_mod
from Brain.context_graph import get_context_graph
from Brain.fast_path import try_fast_path
from Brain.grounding_resolver import resolve_grounding
from Brain.hud_events import get_hud_bus
from Brain.intent_engine import IntentResult
from Brain.intent_router import IntentRouter
from Brain.persona import get_conversation_memory
from Brain.vision_ar import get_vision_ar


class TestUniversalGrounding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.outbox = ob_mod.ApprovalOutbox(db_path=os.path.join(self.tmp.name, "outbox.db"))
        get_context_graph().clear()
        get_conversation_memory().clear()
        get_hud_bus().clear_cards()
        get_hud_bus().update_hud(camera_live=False, state="idle")
        ar = get_vision_ar()
        ar.camera_open = False
        ar.active_targets = []
        ar.tracked_boxes = []

    def tearDown(self):
        get_context_graph().set_os_inspector(None)
        get_context_graph().clear()
        get_conversation_memory().clear()
        get_hud_bus().clear_cards()
        self.outbox.close()
        self.tmp.cleanup()

    def test_01_email_attachment_stickiness_zero_search_and_missing_clarification(self):
        router = IntentRouter()
        sample_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        emails_with_photo = [
            {
                "id": "m1",
                "from": "Sarah <sarah@example.com>",
                "subject": "Sunset photos",
                "snippet": "Attached the photo from tonight.",
                "attachments": [
                    {"filename": "sunset.png", "mimeType": "image/png", "data_b64": sample_b64}
                ],
            }
        ]
        # Register read email via Gmail handler
        with patch("Brain.intent_router.speak_async"), \
             patch.object(router.registry, "execute", return_value=json.dumps({"emails": emails_with_photo, "count": 1, "totalUnread": 1})), \
             patch.object(router.engine, "classify", return_value=IntentResult("GOOGLE_GMAIL", 0.99, "gmail_check_unread", {"limit": 5}, None, "llm")):
            res_mail = router.process("check my email")
            self.assertEqual(res_mail["status"], "success")

        # fast_path MUST NOT treat "open that photo" as an app launch
        self.assertIsNone(try_fast_path("open that photo"))

        # Referential "open that photo" opens MediaViewerCard directly (0 web searches)
        with patch("Brain.intent_router.speak_async"), \
             patch.object(router.engine, "classify", side_effect=AssertionError("Should resolve via SessionContextGraph!")), \
             patch("Brain.persona._call_persona_llm", return_value="Opened Sarah's sunset shot."):
            res_pic = router.process("open that photo")
        self.assertEqual(res_pic["status"], "success")
        self.assertEqual(res_pic["intent"], "MEDIA_VIEW")
        cards = {c["id"]: c for c in get_hud_bus().list_cards()}
        self.assertIn(res_pic["card_id"], cards)
        self.assertEqual(cards[res_pic["card_id"]]["card_type"], "media_viewer")
        self.assertEqual(cards[res_pic["card_id"]]["payload"]["filename"], "sunset.png")

        # Follow-up "reply saying looks great" targets Sarah via Outbox
        with patch.object(ob_mod, "get_outbox", return_value=self.outbox), \
             patch("Brain.intent_router.speak_async"):
            res_rep = router.process("reply saying looks great")
        self.assertEqual(res_rep["status"], "queued_outbox")
        self.assertEqual(res_rep["tool"], "gmail_send")
        self.assertIn("sarah@example.com", res_rep["target"])

        # Email with NO photo -> asks crisp contextual clarification, ZERO web/image search
        get_context_graph().clear()
        get_context_graph().register_email_batch([
            {"id": "m2", "from": "Alex <alex@example.com>", "subject": "Agenda", "snippet": "Meeting at 3pm"}
        ])
        with patch("Brain.intent_router.speak_async"), \
             patch.object(router.engine, "classify", side_effect=AssertionError("Must clarify cleanly without web search!")):
            res_miss = router.process("open that photo")
        self.assertEqual(res_miss["intent"], "GROUNDING_CLARIFICATION")
        self.assertIn("no photo in the current thread", res_miss["response"].lower())

    def test_02_hard_search_quarantine_blocks_unanchored_search(self):
        router = IntentRouter()
        get_context_graph().register_email_batch([
            {"id": "m3", "from": "Dev <dev@example.com>", "subject": "Logs", "snippet": "Plain text only"}
        ])
        with patch("Brain.intent_router.speak_async"):
            # Even if LLM classifier outputs mcp_image_search for referential phrase, quarantine blocks it!
            res = router._handle_action(
                IntentResult("IMAGE_SEARCH", 0.9, "mcp_image_search", {"query": "that photo"}, None, "llm"),
                "show me that photo",
            )
        self.assertEqual(res["intent"], "GROUNDING_CLARIFICATION")
        self.assertTrue(res.get("quarantined_search"))

        # Explicit Google search is allowed
        g_exp = resolve_grounding("google quantum computing basics")
        self.assertTrue(g_exp.explicit_web_search)

    def test_03_folder_and_terminal_stickiness(self):
        from Brain.integrations_loader import get_integration_manager
        router = IntentRouter()

        # Build two real temp subdirectories so ranked size puts "alpha_big" #1
        root = Path(self.tmp.name) / "proj"
        big = root / "alpha_big"
        small = root / "beta_small"
        big.mkdir(parents=True)
        small.mkdir(parents=True)
        (big / "blob.bin").write_bytes(b"X" * 4096)
        (big / "cache.tmp").write_bytes(b"T" * 128)
        (small / "tiny.txt").write_bytes(b"Y" * 32)

        scan_out = get_integration_manager().execute_tool("largest_folders", {"path": str(root), "background": False})
        self.assertEqual(scan_out["status"], "success")

        # Turn 2: "open the biggest one" -> opens alpha_big cleanly
        with patch("Brain.intent_router.speak_async"), \
             patch("Brain.persona._call_persona_llm", return_value="Opened alpha_big."):
            r_open = router.process("open the biggest one")
        self.assertEqual(r_open["intent"], "FOLDER_OPEN")
        self.assertTrue(Path(r_open["path"]).name == "alpha_big")

        # Turn 3: "clean temp files inside it" -> risk-gated confirmation targeting alpha_big's cache.tmp
        with patch("Brain.intent_router.speak_async"):
            r_clean = router.process("clean temp files inside it")
        self.assertEqual(r_clean["status"], "confirmation_required")
        self.assertEqual(r_clean["intent"], "FOLDER_CLEANUP")
        self.assertTrue(any("cache.tmp" in c for c in r_clean["candidates"]))

        # Terminal error stickiness: failed command -> "fix that error" & "run it again"
        get_context_graph().register_terminal_run(
            command="pytest tests/test_foo.py",
            cwd=str(root),
            stdout="",
            stderr="AssertionError: expected 200 got 500",
            exit_code=1,
            card_id="term_1",
        )
        with patch("Brain.intent_router.speak_async"), \
             patch("Brain.persona._call_persona_llm", return_value="Your test expected HTTP 200 but hit 500."):
            r_fix = router.process("fix that error")
        self.assertEqual(r_fix["intent"], "TERMINAL_FIX")
        self.assertIn("AssertionError", r_fix["stderr"])

        g_rerun = resolve_grounding("run it again")
        self.assertEqual(g_rerun.suggested_tool, "rerun_terminal")
        self.assertEqual(g_rerun.suggested_params["command"], "pytest tests/test_foo.py")

    def test_04_foreground_windows_os_app_and_camera_3d_stickiness(self):
        router = IntentRouter()

        # 1) External Windows VS Code window -> "explain this error"
        get_context_graph().set_os_inspector(
            lambda: {
                "hwnd": 101,
                "title": "app.py - Visual Studio Code",
                "process": "Code.exe",
                "is_self_hud": False,
                "focused_name": "Problems",
                "selected_text": "TypeError: unsupported operand type(s) for +: 'int' and 'str'",
                "links": [],
            }
        )
        with patch("Brain.intent_router.speak_async"), \
             patch("Brain.persona._call_persona_llm", return_value="You're adding an integer directly to a string in app.py."):
            r_os = router.process("explain this error")
        self.assertEqual(r_os["intent"], "OS_APP_INSPECT")
        self.assertEqual(r_os["process"], "Code.exe")

        # Chrome with link -> "copy that link"
        get_context_graph().set_os_inspector(
            lambda: {
                "hwnd": 202,
                "title": "Release v2 - Google Chrome",
                "process": "chrome.exe",
                "is_self_hud": False,
                "focused_name": "Address bar",
                "selected_text": "",
                "links": ["https://github.com/beo/release-v2"],
            }
        )
        with patch("Brain.intent_router.speak_async"):
            r_link = router.process("copy that link")
        self.assertEqual(r_link["intent"], "OS_COPY_LINK")
        self.assertEqual(r_link["link"], "https://github.com/beo/release-v2")

        get_context_graph().set_os_inspector(None)

        # 2) Spawn 3D model -> "switch it to solid" / "make it wireframe"
        with patch("Brain.intent_router.speak_async"):
            router.process("Show me a 3D model")
        with patch("Brain.intent_router.speak_async"), \
             patch("Brain.persona._call_persona_llm", return_value="Wireframe enabled."):
            r_3d = router.process("make it wireframe")
        self.assertEqual(r_3d["intent"], "HUD_3D_MUTATE")
        self.assertTrue(r_3d["wireframe"])

        # 3) Camera open & highlight cup -> "what's next to it?"
        with patch("Brain.intent_router.speak_async"), \
             patch("Brain.persona._call_persona_llm", return_value="Locked on the coffee cup."):
            router.process("highlight the coffee cup")
        ar = get_vision_ar()
        ar.tracked_boxes = [
            {"ymin": 200, "xmin": 200, "ymax": 600, "xmax": 450, "label": "coffee cup"},
            {"ymin": 250, "xmin": 500, "ymax": 650, "xmax": 750, "label": "notebook"},
        ]
        with patch("Brain.intent_router.speak_async"), \
             patch("Brain.persona._call_persona_llm", return_value="Right beside the coffee cup is your notebook."):
            r_cam = router.process("what's next to it?")
        self.assertEqual(r_cam["intent"], "VISION_FOLLOWUP")
        self.assertIn("notebook", r_cam["visible_labels"])
