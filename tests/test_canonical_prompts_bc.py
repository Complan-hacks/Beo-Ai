import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from Brain.coding_runner import ConPTYManager
from Brain.compactor import compact_messages, recover_session_state
from Brain.hud_events import get_hud_bus
from Brain.integrations_loader import IntegrationManager
from Brain.live_context import LiveAwarenessLoop, build_telemetry_payload, open_telemetry_card
from Brain.llm_provider import TwoSlotLLMProvider, get_llm_provider
from Brain.macro_store import MacroStore
from Brain.meeting_copilot import MeetingCopilot
from Brain.outreach_agent import OutreachManager
from Brain.rag_engine import HybridRAGStore
from Brain.reflection_agent import ReflectionAgent, is_user_correction
from hud_server import app
from overlay.screen_overlay import OverlayController
from scripts.launch_beo import check_ollama_health, terminate_child_processes
from scripts.start_beo import find_browser_executable, resolve_venv_python


class TestCanonicalPromptsBC(unittest.TestCase):
    def setUp(self):
        get_hud_bus().clear_cards()

    def tearDown(self):
        get_hud_bus().clear_cards()

    def test_canonical_module_exports_and_correction_regex(self):
        self.assertIsNotNone(TwoSlotLLMProvider)
        self.assertIsNotNone(get_llm_provider())
        self.assertIsNotNone(MacroStore)
        self.assertIsNotNone(HybridRAGStore)
        self.assertIsNotNone(compact_messages)
        self.assertIsNotNone(recover_session_state)
        self.assertIsNotNone(ReflectionAgent)
        self.assertIsNotNone(ConPTYManager)
        self.assertIsNotNone(OutreachManager)
        self.assertIsNotNone(LiveAwarenessLoop)
        self.assertIsNotNone(MeetingCopilot)
        self.assertIsNotNone(OverlayController)

        # Prompt B specific regex phrase: "no, do"
        self.assertTrue(is_user_correction("No, do that inside Chrome instead."))
        self.assertTrue(is_user_correction("that's wrong"))

    def test_google_workspace_integration_and_apps_script(self):
        mgr = IntegrationManager()
        tools = {t["name"]: t for t in mgr.list_tools()}
        self.assertIn("workspace_triage_inbox", tools)
        self.assertIn("workspace_calendar_events", tools)
        self.assertIn("workspace_drive_search", tools)

        gs_path = Path(__file__).resolve().parent.parent / "integrations" / "google-workspace" / "apps_script_bridge.gs"
        self.assertTrue(gs_path.exists())
        gs_src = gs_path.read_text(encoding="utf-8")
        self.assertIn("gmailListUnread", gs_src)
        self.assertIn("calendarGetEvents", gs_src)
        self.assertIn("driveListFiles", gs_src)
        self.assertIn("sheetsAppend", gs_src)

    def test_overlay_ws_events_conpty_widget_update_and_telemetry_open(self):
        client = TestClient(app)
        with client.websocket_connect("/ws") as ws:
            snap = ws.receive_json()
            self.assertEqual(snap["type"], "snapshot")

            ctrl = OverlayController()
            ctrl.teach_and_draw("Click Apply", uia_finder=lambda _g: {"name": "Apply", "rect": [10, 20, 60, 25], "source": "uia"})
            evs = [ws.receive_json() for _ in range(3)]
            self.assertTrue(any(e.get("type") == "screen_overlay" and e.get("action") == "pointer" for e in evs))

            r_clr = client.post("/api/overlay/clear")
            self.assertEqual(r_clr.status_code, 200)
            ev_clr = ws.receive_json()
            self.assertEqual(ev_clr.get("type"), "screen_overlay")
            self.assertEqual(ev_clr.get("action"), "clear")

            r_tel = client.post("/api/telemetry/open")
            self.assertEqual(r_tel.status_code, 200)
            self.assertIn("live_telemetry", {c["id"] for c in get_hud_bus().list_cards()})

        # ConPTY emits both terminal_output & widget_update.append_log
        mgr = ConPTYManager()
        sess = mgr.spawn_session(command='python -c "print(\'WIDGET_APPEND_OK\')"')
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and "WIDGET_APPEND_OK" not in sess.buffer:
            time.sleep(0.1)
        self.assertIn("WIDGET_APPEND_OK", sess.buffer)
        mgr.kill_all()

        # Health alias & Launch helpers
        self.assertEqual(client.get("/health").status_code, 200)
        self.assertTrue(client.get("/health").json()["spa_built"])
        self.assertTrue(Path(resolve_venv_python()).exists())
        _ = find_browser_executable()

        with patch("Brain.router.ModelRouter.auto_detect_ollama_models", return_value=["qwen3:4b"]):
            self.assertEqual(check_ollama_health(), ["qwen3:4b"])
        terminate_child_processes()


if __name__ == "__main__":
    unittest.main()
