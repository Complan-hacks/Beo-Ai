import os
import sys
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from Brain.conpty_agent import ConPTYManager
from Brain.hud_events import get_hud_bus
from Brain.live_awareness import (
    LiveAwarenessLoop,
    MeetingCopilot,
    build_telemetry_payload,
    open_telemetry_card,
)
from Brain.outreach_engine import OutreachManager, triage_inbox
from UI.tray_runner import build_beo_tray_image, shutdown_all_children
from hud_server import app


class TestPhaseC4AgentsCopilotTray(unittest.TestCase):
    def test_conpty_spawn_stream_and_kill(self):
        mgr = ConPTYManager()
        sess = mgr.spawn_session(command='python -c "print(\'CONPTY_HELLO\')"')
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and "CONPTY_HELLO" not in sess.buffer:
            time.sleep(0.1)
        self.assertIn("CONPTY_HELLO", sess.buffer)
        mgr.kill_all()
        self.assertEqual(mgr.active_count(), 0)

    def test_inbox_triage_and_outreach_batch_lifecycle(self):
        t_res = triage_inbox(
            fetch_fn=lambda _n: {
                "status": "success",
                "adapter": "apps_script",
                "totalUnread": 2,
                "emails": [
                    {"from": "Alex <alex@co.com>", "subject": "Urgent deadline today", "snippet": "Please confirm."},
                    {"from": "News <news@co.com>", "subject": "Digest", "snippet": "Weekly reads."},
                ],
            }
        )
        self.assertEqual(t_res["status"], "success")
        self.assertIn("Urgent deadline today", t_res["response"])
        cards = {c["id"]: c for c in get_hud_bus().list_cards()}
        self.assertIn("inbox_triage", cards)

        om = OutreachManager()
        batch = om.create_batch("Beo AI beta", ["alice@example.com", "bob@example.com"])
        bid = batch["batch_id"]
        self.assertEqual(len(batch["drafts"]), 2)
        d1 = batch["drafts"][0]["id"]
        d2 = batch["drafts"][1]["id"]

        self.assertTrue(om.update_draft(bid, d1, subject="Edited Beta Subject"))
        self.assertIsNotNone(om.regenerate_draft(bid, d2))
        gate_res = om.queue_for_send(bid, draft_id=d1)
        self.assertEqual(gate_res["status"], "confirmation_required")
        from Brain.integrations_loader import get_integration_manager
        queued = get_integration_manager().resolve_gate(gate_res["card_id"], approved=True)
        self.assertEqual(queued["status"], "queued_outbox")
        self.assertEqual(len(queued["queued_ids"]), 1)

        self.assertTrue(om.delete_draft(bid, d2))
        self.assertTrue(om.delete_all(bid))

    def test_live_awareness_interrupt_threshold_and_meeting_copilot(self):
        alerts = []
        loop = LiveAwarenessLoop(interval=8.0, notify_cb=lambda m: alerts.append(m))
        block = loop.build_live_context_block()
        self.assertIn("<live_context>", block)
        self.assertIn("Foreground App:", block)

        with patch.dict(os.environ, {"BEO_INTERRUPT_THRESHOLD": "8"}, clear=False):
            self.assertFalse(loop.maybe_interrupt(5, "Low priority"))
            self.assertTrue(loop.maybe_interrupt(9, "Meeting in 2 minutes"))
            self.assertEqual(alerts, ["Meeting in 2 minutes"])

        mc = MeetingCopilot()
        mc.ingest_turn("System", "Can your agent handle Windows ConPTY terminals?")
        mc.ingest_turn("You", "Yes, pywinpty streams live ANSI output to xterm cards.")
        sug = mc.suggest_next_reply(llm_fn=lambda _c: "- Mention zero-OAuth Workspace + Risk Gate.\n- Offer a quick live demo.")
        self.assertTrue(sug["silent"])
        self.assertEqual(len(sug["bullets"]), 2)
        self.assertIn("copilot_suggestion", {c["id"] for c in get_hud_bus().list_cards()})

    def test_telemetry_tray_image_and_api_routes(self):
        payload = build_telemetry_payload()
        self.assertIn("latency_waterfall", payload)
        self.assertIn("cpu_percent", payload)
        open_telemetry_card()
        self.assertIn("live_telemetry", {c["id"] for c in get_hud_bus().list_cards()})

        img = build_beo_tray_image()
        self.assertEqual(img.size, (64, 64))
        shutdown_all_children()

        client = TestClient(app)
        r = client.get("/api/telemetry")
        self.assertEqual(r.status_code, 200)
        self.assertIn("latency_waterfall", r.json())


if __name__ == "__main__":
    unittest.main()
