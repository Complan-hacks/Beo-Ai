import base64
import io
import json
import unittest

from fastapi.testclient import TestClient
from PIL import Image

from Brain.hud_events import get_hud_bus
from SpeechToText.voice_pipeline import GlobalVoiceHotkeys, clean_dictation_text, run_dictate_anywhere_once
from hud_server import app
from overlay.screen_overlay import OverlayController, scale_normalized_box_to_screen


def _png_bytes(w: int = 320, h: int = 180) -> bytes:
    img = Image.new("RGB", (w, h), (15, 20, 28))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestPhaseC1Overlay(unittest.TestCase):
    def setUp(self):
        get_hud_bus().clear_cards()
        get_hud_bus().set_state("idle", subtitle="")

    def tearDown(self):
        get_hud_bus().clear_cards()

    def test_01_mss_crop_payload_serialization_and_ws_circle_to_ask(self):
        ctrl = OverlayController(
            vision_qa_fn=lambda _img, q: f"Analyzed '{q}': TypeError on line 14. Check optional key."
        )
        fake_crop = _png_bytes(240, 140)
        fake_full = _png_bytes(1920, 1080)

        def fake_cap(region=None):
            return (fake_crop, (region[2], region[3])) if region else (fake_full, (1920, 1080))

        payload = ctrl.build_circle_to_ask_payload((120, 80, 240, 140), "Fix this error", screen_capture_fn=fake_cap)
        self.assertEqual(payload["type"], "user_text_command")
        self.assertEqual(payload["source"], "circle_to_ask")
        self.assertEqual(payload["crop_box"], [120, 80, 240, 140])
        self.assertEqual(base64.b64decode(payload["image_b64"]), fake_crop)
        self.assertTrue(len(payload["full_context_b64"]) > 20)

        # Verify downscaled full context fits <= 640x360
        thumb = Image.open(io.BytesIO(base64.b64decode(payload["full_context_b64"])))
        self.assertLessEqual(thumb.width, 640)
        self.assertLessEqual(thumb.height, 360)

        client = TestClient(app)
        with client.websocket_connect("/ws") as ws:
            snap = ws.receive_json()
            self.assertEqual(snap["type"], "snapshot")
            # Analyze payload directly and verify HUD GlanceCard creation
            res = ctrl.analyze_circle_payload(payload)
            self.assertEqual(res["status"], "success")
            self.assertIn("circle_to_ask", {c["id"] for c in get_hud_bus().list_cards()})
            self.assertTrue(ctrl.ignore_cursor_events)

    def test_02_coordinate_scaling_screen_overlay_modes_and_teach_pointer(self):
        scaled = scale_normalized_box_to_screen([250, 500, 350, 700], 1920, 1080)
        self.assertEqual(scaled, [960, 270, 384, 108])

        client = TestClient(app)
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()

            ctrl = OverlayController(
                vision_qa_fn=lambda _img, _q: json.dumps(
                    {
                        "steps": [
                            {"ymin": 100, "xmin": 200, "ymax": 150, "xmax": 320, "instruction": "Click Settings"},
                            {"ymin": 400, "xmin": 500, "ymax": 450, "xmax": 620, "instruction": "Enable Toggle"},
                        ]
                    }
                )
            )
            sample = _png_bytes(1920, 1080)
            res = ctrl.teach_and_draw(
                "open settings",
                uia_finder=lambda _g: None,
                screen_capture_fn=lambda _r=None: (sample, (1920, 1080)),
            )
            self.assertEqual(res["status"], "success")
            self.assertEqual(len(res["steps"]), 2)
            self.assertEqual(res["steps"][0]["rect"], [384, 108, 230, 54])
            self.assertTrue(ctrl.ignore_cursor_events)

            ev_ptr = ws.receive_json()
            self.assertEqual(ev_ptr["type"], "screen_overlay")
            self.assertEqual(ev_ptr["mode"], "pointer")

            ctrl.show_bboxes([{"rect": [10, 20, 100, 50], "label": "ERROR_LOG"}])
            evs = [ws.receive_json() for _ in range(3)]
            self.assertTrue(any(e.get("type") == "screen_overlay" and e.get("mode") == "bbox_list" for e in evs))

            nxt = ctrl.next_step()
            self.assertEqual(nxt["step"], 2)
            self.assertEqual(ctrl.next_step(), None)
            self.assertEqual(ctrl.mode, "idle")

    def test_03_hotkey_lifecycle_and_dictate_anywhere_cleanup(self):
        triggered = []
        hk = GlobalVoiceHotkeys(
            on_command=lambda t: triggered.append(("cmd", t)),
            on_dictate=lambda: triggered.append(("dictate", "")),
            on_circle_ask=lambda: triggered.append(("circle", "")),
        )
        hk.start()
        self.assertIsNotNone(hk._thread)
        self.assertTrue(hk._thread.is_alive())
        hk.stop()
        hk._thread.join(timeout=1.0)
        self.assertFalse(hk._thread.is_alive())

        cleaned = clean_dictation_text("um yeah uh we can ship now, you know")
        self.assertNotIn("um ", cleaned.lower())
        self.assertNotIn("uh ", cleaned.lower())
        self.assertTrue(cleaned[0].isupper())

        typed = []
        out = run_dictate_anywhere_once(
            capture_fn=lambda: b"\x01\x00" * 600,
            transcribe_fn=lambda _b: "um open settings panel",
            inject_fn=lambda s: typed.append(s),
        )
        self.assertEqual(out["status"], "success")
        self.assertEqual(len(typed), 1)
        self.assertTrue(typed[0].startswith("Open settings panel"))


if __name__ == "__main__":
    unittest.main()
