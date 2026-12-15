"""Phase A verification tests: Beo Rose Spatial HUD server, WS bridge, cards & edits."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import Brain.outbox as ob_mod
import shared_state
from Brain.guards import get_loop_guard
from Brain.hud_events import HUDEventBus, get_hud_bus
from Brain.policy import get_approval_manager, get_policy_state
from hud_server import app


class PhaseAHudTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.outbox = ob_mod.ApprovalOutbox(db_path=os.path.join(self.tmp.name, "safety.db"))
        get_hud_bus().clear_cards()
        get_hud_bus().set_state("idle", subtitle="")
        get_policy_state().clear_all()
        get_approval_manager().reset()
        get_loop_guard().clear()

    def tearDown(self):
        get_hud_bus().clear_cards()
        self.outbox.close()
        self.tmp.cleanup()

    def test_01_frontend_dist_built_and_served(self):
        dist_index = Path(__file__).resolve().parent.parent / "frontend" / "dist" / "index.html"
        self.assertTrue(dist_index.exists(), "frontend/dist/index.html missing; run npm run build")
        client = TestClient(app)
        h = client.get("/api/health").json()
        self.assertEqual(h["status"], "ok")
        self.assertEqual(h["assistant"], "BEO")
        self.assertTrue(h["spa_built"])
        root = client.get("/")
        self.assertEqual(root.status_code, 200)
        self.assertIn("BEO // Rose Spatial HUD", root.text)

    def test_02_websocket_snapshot_live_broadcast_and_state_sync(self):
        client = TestClient(app)
        with client.websocket_connect("/ws") as ws:
            snap = ws.receive_json()
            self.assertEqual(snap["type"], "snapshot")
            self.assertEqual(snap["hud"]["state"], "idle")

            shared_state.set_listening(True)
            ev1 = ws.receive_json()
            ev1_b = ws.receive_json()
            self.assertEqual(ev1["hud"]["state"], "listening")
            self.assertTrue(ev1_b["hud"]["mic_active"])

            get_hud_bus().upsert_card(
                "glance",
                "Scan Card",
                {"header": "Folder Scan", "metric_row": [{"label": "Files", "value": "42"}]},
                card_id="scan_1",
            )
            ev2 = ws.receive_json()
            self.assertEqual(ev2["type"], "card_upsert")
            self.assertEqual(ev2["card"]["id"], "scan_1")

            shared_state.set_listening(False)

    def test_03_multi_widget_workspace_minimize_edit_confirm_and_close(self):
        client = TestClient(app)

        # Spawn all 3 demo cards (Glance, WebGL3D, Confirmation)
        r_demo = client.post("/api/workspace/demo")
        self.assertEqual(r_demo.status_code, 200)
        self.assertEqual(r_demo.json()["cards"], 3)

        # Minimize one card (goes to top pill bar) & restore it
        r_min = client.post("/api/card/demo_3d/minimize", json={"minimized": True})
        self.assertTrue(r_min.json()["card"]["minimized"])
        r_res = client.post("/api/card/demo_3d/minimize", json={"minimized": False})
        self.assertFalse(r_res.json()["card"]["minimized"])

        # Fast zero-LLM 3D viewer command + time command
        with patch("Brain.intent_router.speak_async"):
            r_3d = client.post("/api/command", json={"text": "open 3d viewer"}).json()
            self.assertEqual(r_3d["intent"], "HUD_3D_VIEWER")

            r_time = client.post("/api/command", json={"text": "what time is it"}).json()
            self.assertEqual(r_time["status"], "success")

        # ConfirmationCard flow with inline edited arguments!
        with patch.object(ob_mod, "get_outbox", return_value=self.outbox), \
             patch("Brain.intent_router.speak_async"):
            q = client.post("/api/command", json={"text": "send a WhatsApp to Rahul saying hi"}).json()
            self.assertEqual(q["status"], "queued_outbox")
            oid = q["outbox_id"]
            card_id = f"confirm_outbox_{oid}"

            cards = {c["id"]: c for c in client.get("/api/state").json()["cards"]}
            self.assertIn(card_id, cards)
            self.assertEqual(cards[card_id]["card_type"], "confirmation")

            # Edit the message right from the ConfirmationCard before approving
            seen_payloads = []
            with patch.object(self.outbox, "_default_execute", side_effect=lambda it: seen_payloads.append(it["payload"]) or "Sent."):
                done = client.post(
                    "/api/confirm",
                    json={"card_id": card_id, "approved": True, "edited_args": {"message": "edited from HUD"}},
                ).json()

            self.assertEqual(done["status"], "success")
            self.assertEqual(done["response"], "Done.")
            self.assertEqual(seen_payloads[0]["message"], "edited from HUD")

            cards_after = {c["id"]: c for c in client.get("/api/state").json()["cards"]}
            self.assertNotIn(card_id, cards_after)


if __name__ == "__main__":
    unittest.main()
