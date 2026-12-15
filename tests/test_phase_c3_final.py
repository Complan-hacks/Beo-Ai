import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from Brain.hud_events import get_hud_bus
from Brain.hybrid_rag import HybridRAGStore
from Brain.live_context import LiveAwarenessLoop, build_telemetry_payload, open_telemetry_card
from Brain.meeting_copilot import MeetingCopilot
from Brain.reflection_agent import ReflectionAgent
from Brain.router import get_latency_tracker
from hud_server import app
from scripts.start_beo import build_tray_controller, check_ollama_health, cleanup_children


class TestPhaseC3Final(unittest.TestCase):
    def setUp(self):
        get_hud_bus().clear_cards()
        get_hud_bus().update_hud(meeting_active=False)

    def tearDown(self):
        get_hud_bus().clear_cards()
        get_hud_bus().update_hud(meeting_active=False)

    def test_01_live_context_generation_and_interrupt_threshold(self):
        loop = LiveAwarenessLoop(interval=8.0)
        loop._last_cal_fetch = time.monotonic()
        loop._cached_events = [
            {"title": "Standup", "start": "2026-12-11T11:00:00+05:30", "end": "2026-12-11T11:30:00+05:30"},
            {"title": "Design Review", "start": "2026-12-11T11:15:00+05:30", "end": "2026-12-11T12:00:00+05:30"},
        ]
        snap = loop.refresh_once()
        self.assertIn("foreground_process", snap)
        self.assertGreaterEqual(len(snap["schedule_conflicts"]), 1)

        block = loop.build_live_context_block()
        self.assertIn("<live_context>", block)
        self.assertIn("Conflicts:", block)
        self.assertIn("Open Widgets:", block)

        spoken = []
        loop._notify_cb = lambda msg: spoken.append(msg)
        with patch.dict(os.environ, {"INTERRUPT_THRESHOLD": "8"}, clear=False):
            self.assertFalse(loop.maybe_interrupt(6, "Low urgency"))
            self.assertTrue(loop.maybe_interrupt(9, "Urgent: Standup starts in 3 minutes"))
            self.assertEqual(spoken, ["Urgent: Standup starts in 3 minutes"])

    def test_02_meeting_copilot_notes_silent_assist_and_rag_indexing(self):
        mc = MeetingCopilot()
        res_start = mc.start()
        self.assertTrue(res_start["active"])
        self.assertTrue(get_hud_bus().get_snapshot()["hud"]["meeting_active"])

        mc.ingest_turn("System", "We will finalize the Phase C3 launch deadline by Friday.")
        mc.ingest_turn("You", "I will send the telemetry dashboard link today.")
        cards = {c["id"]: c for c in get_hud_bus().list_cards()}
        self.assertIn("meeting_notes", cards)
        self.assertIn("MEETING // LIVE NOTES", cards["meeting_notes"]["title"])

        sug = mc.suggest_next_reply(llm_fn=lambda _c: "- Confirm Friday launch deadline.\n- Share TelemetryCard link.")
        self.assertTrue(sug["silent"])
        self.assertIn("copilot_suggestion", {c["id"] for c in get_hud_bus().list_cards()})

        res_stop = mc.stop()
        self.assertFalse(res_stop["active"])
        self.assertFalse(get_hud_bus().get_snapshot()["hud"]["meeting_active"])
        self.assertGreaterEqual(res_stop.get("indexed_chunks", 0), 1)

    def test_03_telemetry_waterfall_trace_inspector_and_tray_lifecycle(self):
        lt = get_latency_tracker()
        lt.record("wake", 12.0)
        lt.record("stt", 185.0)
        lt.record("route", 2.0)
        lt.record("llm", 310.0)
        lt.record("tts", 95.0)

        payload = build_telemetry_payload()
        self.assertEqual(payload["latency_waterfall"]["stt"], 185.0)
        self.assertIn("routing_tier", payload)
        self.assertIn("estimated_cost_saved_usd", payload)
        self.assertIn("rag_trace", payload)
        self.assertIn("reflection_lessons", payload)

        open_telemetry_card()
        tel_card = {c["id"]: c for c in get_hud_bus().list_cards()}["live_telemetry"]
        self.assertEqual(tel_card["title"], "TELEMETRY // ENGINE TRACE")

        client = TestClient(app)
        r = client.get("/api/telemetry")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["latency_waterfall"]["llm"], 310.0)

        tray = build_tray_controller("http://127.0.0.1:8000", children=[])
        self.assertIn("open_hud", tray["handlers"])
        self.assertIn("toggle_wake", tray["handlers"])
        self.assertIn("toggle_copilot", tray["handlers"])
        self.assertIn("open_telemetry", tray["handlers"])
        self.assertIn("quit", tray["handlers"])
        tray["handlers"]["toggle_wake"]()
        self.assertFalse(tray["wake_state"]["enabled"])
        with patch("Brain.router.ModelRouter.auto_detect_ollama_models", return_value=["qwen3:4b"]):
            self.assertEqual(check_ollama_health(), ["qwen3:4b"])
        cleanup_children([])


if __name__ == "__main__":
    unittest.main()
