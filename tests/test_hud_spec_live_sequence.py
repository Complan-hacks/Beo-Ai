import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from Brain.hud_events import get_hud_bus
from Brain.vision_ar import VisionARService
from hud_server import app


class TestHudSpecLiveSequence(unittest.TestCase):
    def setUp(self):
        get_hud_bus().clear_cards()
        get_hud_bus().set_state("idle", subtitle="")
        get_hud_bus().update_hud(camera_live=False)

    def tearDown(self):
        get_hud_bus().clear_cards()
        get_hud_bus().update_hud(camera_live=False)

    def test_live_two_command_parallel_tiling_and_audio_cues(self):
        spoken = []
        client = TestClient(app)

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            proj = home / "Desktop" / "projects"
            (proj / "big-repo").mkdir(parents=True)
            (proj / "small-app").mkdir(parents=True)
            (proj / "big-repo" / "weights.bin").write_bytes(b"a" * 8192)
            (proj / "small-app" / "main.py").write_bytes(b"print('ok')")

            with (
                client.websocket_connect("/ws") as ws,
                patch("Brain.intent_router.speak_async", side_effect=lambda txt: spoken.append(txt)),
                patch("TextToSpeech.Fast_DF_TTS.speak", side_effect=lambda txt, **kw: spoken.append(txt)),
                patch("pathlib.Path.home", return_value=home),
            ):
                snap = ws.receive_json()
                self.assertEqual(snap["type"], "snapshot")

                # Command 1: Largest folder inside Desktop/projects
                r1 = client.post("/api/command", json={"text": "What is the largest folder inside Desktop/projects?"}).json()
                self.assertEqual(r1["status"], "success")
                self.assertTrue(any("One sec" in s and "boss" in s for s in spoken))

                # Drain initial WS events (endpoint sfx, thinking state, Window 1 spawn)
                events = []
                for _ in range(8):
                    try:
                        events.append(ws.receive_json())
                    except Exception:
                        break
                self.assertTrue(any(e.get("type") == "sfx" and e.get("cue") == "endpoint" for e in events))

                # Command 2 mid-scan: Show me a 3D model (Window 2 spawns beside Window 1 cleanly!)
                r2 = client.post("/api/command", json={"text": "Show me a 3D model"}).json()
                self.assertEqual(r2["intent"], "HUD_3D_VIEWER")
                self.assertTrue(any("Checking." in s for s in spoken))

                # Wait briefly for background scan to finish & verify BOTH floating windows stay open simultaneously
                time.sleep(0.35)
                cards = get_hud_bus().list_cards()
                card_titles = [c["title"] for c in cards if not c.get("minimized")]
                self.assertGreaterEqual(len(card_titles), 2)
                self.assertTrue(any("SHELL // DESKTOP/PROJECTS" in t for t in card_titles))
                self.assertTrue(any("3D_VIEW // MODEL" in t for t in card_titles))

    def test_witty_camera_ar_persona_and_frontend_spec_components(self):
        ar = VisionARService()
        r_cam = ar.handle_command("open the camera")
        self.assertIn("Camera's on", r_cam["response"])

        r_hi = ar.handle_command("highlight the keyboard, coffee cup, and pumpkin")
        self.assertEqual(r_hi["targets"], ["keyboard", "coffee cup", "pumpkin"])
        self.assertIn("Three for three", r_hi["response"])

        r_add = ar.handle_command("add the mouse as well")
        self.assertEqual(r_add["targets"], ["keyboard", "coffee cup", "pumpkin", "mouse"])
        self.assertIn("All four now", r_add["response"])

        r_only = ar.handle_command("clear everything other than the pumpkin")
        self.assertEqual(r_only["targets"], ["pumpkin"])

        root = Path(__file__).resolve().parent.parent / "frontend" / "src"
        self.assertTrue((root / "components" / "BeoOrb.tsx").exists())
        self.assertTrue((root / "components" / "HudChrome.tsx").exists())
        self.assertTrue((root / "components" / "WorkspaceCanvas.tsx").exists())
        self.assertTrue((root / "components" / "cards" / "CameraARCard.tsx").exists())
        self.assertTrue((root / "utils" / "soundEngine.ts").exists())

        se_src = (root / "utils" / "soundEngine.ts").read_text(encoding="utf-8")
        for method in ("playEndpointChime", "playWindowPop", "playLockOnTick", "playConfirmAlert", "playOrbDock"):
            self.assertIn(method, se_src)


if __name__ == "__main__":
    unittest.main()
