import io
import json
import unittest

from fastapi.testclient import TestClient
from PIL import Image

from Brain.hud_events import get_hud_bus
from Brain.vision_ar import VisionARService
from UI.screen_overlay import OverlayController
from hud_server import app


def _make_sample_png_bytes(w: int = 160, h: int = 90) -> bytes:
    img = Image.new("RGB", (w, h), (18, 22, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestPhaseC2VisionAndOverlay(unittest.TestCase):
    def test_vision_ar_target_mutations_and_frame_cache(self):
        calls = {"n": 0}

        def fake_vision(_bytes, tgts):
            calls["n"] += 1
            return [
                {"ymin": 100, "xmin": 120, "ymax": 400, "xmax": 450, "label": t}
                for t in tgts
            ]

        svc = VisionARService(vision_fn=fake_vision)
        r1 = svc.handle_command("open the camera")
        self.assertEqual(r1["intent"], "VISION_CAMERA_OPEN")
        self.assertTrue(svc.camera_open)
        self.assertTrue(get_hud_bus().get_snapshot()["hud"]["camera_live"])

        r2 = svc.handle_command("highlight the keyboard, coffee cup, and notebook")
        self.assertEqual(r2["targets"], ["keyboard", "coffee cup", "notebook"])

        r3 = svc.handle_command("highlight the mouse as well")
        self.assertEqual(r3["targets"], ["keyboard", "coffee cup", "notebook", "mouse"])

        sample = _make_sample_png_bytes()
        g1 = svc.ground_frame(sample)
        self.assertEqual(len(g1["boxes"]), 4)
        self.assertEqual(calls["n"], 1)

        # Identical frame hash skips redundant Vision API call
        g2 = svc.ground_frame(sample)
        self.assertTrue(g2["skipped"])
        self.assertEqual(calls["n"], 1)

        r4 = svc.handle_command("clear everything other than the notebook")
        self.assertEqual(r4["targets"], ["notebook"])
        self.assertEqual(len(svc.tracked_boxes), 1)
        self.assertEqual(svc.tracked_boxes[0]["label"], "notebook")

        r5 = svc.handle_command("close camera")
        self.assertFalse(svc.camera_open)
        self.assertFalse(get_hud_bus().get_snapshot()["hud"]["camera_live"])

    def test_overlay_circle_to_ask_and_teach_pointer(self):
        sample = _make_sample_png_bytes(320, 180)

        def fake_capture(region=None):
            return sample, (region[2], region[3]) if region else (1920, 1080)

        ctrl = OverlayController(
            vision_qa_fn=lambda _img, q: (
                json.dumps({"steps": [{"ymin": 200, "xmin": 300, "ymax": 280, "xmax": 420, "instruction": "Click Settings gear"}]})
                if "Where do I click" in q
                else "NullPointerException at line 42. Check initialized client object."
            )
        )

        ctrl.set_ignore_cursor_events(False)
        res_c = ctrl.circle_to_ask((100, 100, 220, 120), "Fix this error", screen_capture_fn=fake_capture)
        self.assertEqual(res_c["status"], "success")
        self.assertTrue(ctrl.ignore_cursor_events)
        cards = {c["id"]: c for c in get_hud_bus().list_cards()}
        self.assertIn("circle_to_ask", cards)

        # UIA path
        res_uia = ctrl.teach_and_draw(
            "click Send",
            uia_finder=lambda _g: {"name": "Send", "rect": [500, 700, 80, 32], "source": "uia"},
        )
        self.assertEqual(res_uia["status"], "success")
        self.assertEqual(res_uia["steps"][0]["rect"], [500, 700, 80, 32])
        self.assertTrue(ctrl.ignore_cursor_events)

        # Vision fallback path when UIA misses
        res_vis = ctrl.teach_and_draw(
            "open display settings",
            uia_finder=lambda _g: None,
            screen_capture_fn=fake_capture,
        )
        self.assertEqual(res_vis["status"], "success")
        self.assertEqual(res_vis["steps"][0]["source"], "vision")

        client = TestClient(app)
        self.assertEqual(client.get("/api/vision/state").status_code, 200)


if __name__ == "__main__":
    unittest.main()
