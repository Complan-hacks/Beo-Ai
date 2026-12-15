import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from Brain.coding_runner import ConPTYManager
from Brain.hud_events import get_hud_bus
from Brain.integrations_loader import IntegrationManager, get_integration_manager
from Brain.outreach_agent import OutreachManager, triage_inbox
from Brain.watchers import WatchEngine
from hud_server import app


class TestPhaseC2Agents(unittest.TestCase):
    def setUp(self):
        get_hud_bus().clear_cards()
        get_hud_bus().set_state("idle", subtitle="")

    def tearDown(self):
        get_hud_bus().clear_cards()

    def test_01_conpty_streaming_alongside_concurrent_window(self):
        client = TestClient(app)
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()

            # Spawn a second parallel Glance window first
            get_hud_bus().upsert_card(
                card_type="glance",
                card_id="concurrent_scan",
                title="SHELL // DESKTOP/PROJECTS",
                payload={"header": "Scanning...", "progress_bar": {"label": "Files", "value": 50, "max": 100}},
            )

            mgr = ConPTYManager()
            sess = mgr.spawn_session(command='python -c "print(\'HEDWIG_CONPTY_OK\')"')
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and "HEDWIG_CONPTY_OK" not in sess.buffer:
                time.sleep(0.1)
            self.assertIn("HEDWIG_CONPTY_OK", sess.buffer)

            evs = []
            for _ in range(4):
                e = ws.receive_json()
                evs.append(e)
                if e.get("type") == "widget_update" and e.get("action") == "append_log":
                    break
            self.assertTrue(any(e.get("type") == "widget_update" and e.get("action") == "append_log" for e in evs))

            # Both ConPTY TerminalCard and concurrent Scan window remain active together
            card_ids = {c["id"] for c in get_hud_bus().list_cards()}
            self.assertIn("concurrent_scan", card_ids)
            self.assertIn(sess.card_id, card_ids)
            mgr.kill_all()

    def test_02_risk_gate_on_outreach_and_whatsapp_dry_run(self):
        # 1. OutreachCard Risk Gate: Send & Send All halt behind ConfirmationCard until approved
        om = OutreachManager(draft_fn=lambda rec, top: {"subject": f"Re: {top}", "body": f"Hi {rec}"})
        batch = om.create_batch("Phase C2 demo", ["dev@example.com", "pm@example.com"])
        bid = batch["batch_id"]
        d1 = batch["drafts"][0]["id"]

        g_single = om.queue_for_send(bid, draft_id=d1)
        self.assertEqual(g_single["status"], "confirmation_required")
        self.assertEqual(get_hud_bus().get_snapshot()["hud"]["state"], "confirming")
        approved_single = get_integration_manager().resolve_gate(g_single["card_id"], approved=True)
        self.assertEqual(approved_single["status"], "queued_outbox")

        g_all = om.queue_for_send(bid, draft_id=None)
        self.assertEqual(g_all["status"], "confirmation_required")
        self.assertEqual(g_all["count"], 2)
        approved_all = get_integration_manager().resolve_gate(g_all["card_id"], approved=True)
        self.assertEqual(len(approved_all["queued_ids"]), 2)

        # 2. WhatsApp UIA destructive Risk Gate + dry-run execution with live step narration
        mgr = IntegrationManager()
        wa_gate = mgr.execute_tool(
            "whatsapp_send_message",
            {"contact": "Rahul", "message": "Ship ready", "dry_run": True},
            approved=False,
        )
        self.assertEqual(wa_gate["status"], "confirmation_required")
        self.assertEqual(wa_gate["access_level"], "destructive")

        wa_done = mgr.resolve_gate(
            wa_gate["card_id"],
            approved=True,
            edited_args={"contact": "Rahul", "message": "Ship ready v2", "dry_run": True},
        )
        self.assertEqual(wa_done["status"], "success")
        self.assertTrue(wa_done["dry_run"])
        self.assertEqual(wa_done["message"], "Ship ready v2")
        self.assertGreaterEqual(len(wa_done["narration"]), 4)

    def test_03_google_workspace_triage_and_watchers_trigger(self):
        tri = triage_inbox(
            fetch_fn=lambda _n: {
                "status": "success",
                "adapter": "apps_script",
                "totalUnread": 1,
                "emails": [{"from": "Founder <f@co.com>", "subject": "Urgent investor update", "snippet": "Check numbers."}],
            }
        )
        self.assertEqual(tri["status"], "success")
        self.assertIn("Urgent investor update", tri["response"])
        self.assertIn("inbox_triage", {c["id"] for c in get_hud_bus().list_cards()})

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = Path(tmp) / "builds"
            watch_dir.mkdir()
            db_path = str(Path(tmp) / "beo_memory.db")
            we = WatchEngine(db_path=db_path)

            wid_f = we.watch_folder(str(watch_dir))
            (watch_dir / "bundle.exe").write_bytes(b"ok")
            hits_f = we.poll_once()
            self.assertEqual(len(hits_f), 1)
            self.assertIn(f"watch_{wid_f}", {c["id"] for c in get_hud_bus().list_cards()})

            wid_p = we.watch_process("cargo build")
            self.assertEqual(we.poll_once(process_check_fn=lambda _p: True), [])
            hits_p = we.poll_once(process_check_fn=lambda _p: False)
            self.assertEqual(len(hits_p), 1)
            self.assertIn(f"watch_{wid_p}", {c["id"] for c in get_hud_bus().list_cards()})
            we.close()


if __name__ == "__main__":
    unittest.main()
