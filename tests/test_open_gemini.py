"""Unit & typed-mode tests for Tools/open_gemini.py and Claude-to-Gemini replacement."""

import os
import unittest
from pathlib import Path
from unittest.mock import patch

import Tools.open_gemini as og_mod
import typed_cli
from Brain.fast_path import try_fast_path
from Brain.guards import get_undo_stack
from Brain.policy import RiskTier, get_policy_state, get_tool_tier
from Brain.tools_registry import ToolsRegistry


class OpenGeminiTests(unittest.TestCase):
    def setUp(self):
        get_policy_state().clear_all()

    def test_01_path1_installed_app_and_window_poll(self):
        spoken = []
        with patch.object(og_mod, "find_start_menu_shortcut", return_value=r"C:\Fake\Google Gemini.lnk"), \
             patch("os.startfile", create=True) as mock_start, \
             patch.object(og_mod, "wait_for_window", return_value="Google Gemini"):
            res = og_mod.open_gemini(speak_fn=spoken.append)

        mock_start.assert_called_once_with(r"C:\Fake\Google Gemini.lnk")
        self.assertEqual(res["path_used"], "app")
        self.assertTrue(res["window_found"])
        self.assertEqual(spoken, ["Opening the Gemini app.", "Gemini is open."])

    def test_02_path2_missing_app_opens_chrome_and_honest_timeout(self):
        spoken_ok = []
        with patch.object(og_mod, "_launch_installed_app", return_value=False), \
             patch.object(og_mod, "find_chrome_executable", return_value=r"C:\Program Files\Google\Chrome\Application\chrome.exe"), \
             patch.object(og_mod, "_launch_chrome_url") as mock_chrome, \
             patch.object(og_mod, "wait_for_window", return_value="Gemini - Google Chrome"):
            res = og_mod.open_gemini(speak_fn=spoken_ok.append)

        mock_chrome.assert_called_once_with(
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            "https://gemini.google.com/app",
        )
        self.assertEqual(res["path_used"], "chrome")
        self.assertTrue(res["window_found"])
        self.assertEqual(spoken_ok, ["Gemini app isn't installed, opening it in Chrome.", "Gemini is open."])

        # Window never appears -> honest timeout report
        spoken_timeout = []
        with patch.object(og_mod, "_launch_installed_app", return_value=False), \
             patch.object(og_mod, "find_chrome_executable", return_value=r"C:\Program Files\Google\Chrome\Application\chrome.exe"), \
             patch.object(og_mod, "_launch_chrome_url"), \
             patch.object(og_mod, "wait_for_window", return_value=None):
            res_to = og_mod.open_gemini(speak_fn=spoken_timeout.append, window_timeout=0.1)

        self.assertFalse(res_to["window_found"])
        self.assertIn("didn't see a Gemini window", res_to["response"])
        self.assertNotIn("Gemini is open.", res_to["response"])

    def test_03_path3_missing_chrome_opens_default_browser(self):
        spoken = []
        with patch.object(og_mod, "_launch_installed_app", return_value=False), \
             patch.object(og_mod, "find_chrome_executable", return_value=None), \
             patch.object(og_mod, "_launch_default_browser") as mock_browser, \
             patch.object(og_mod, "wait_for_window", return_value="Gemini"):
            res = og_mod.open_gemini(speak_fn=spoken.append)

        mock_browser.assert_called_once_with("https://gemini.google.com/app")
        self.assertEqual(res["path_used"], "browser")
        self.assertEqual(spoken[0], "Chrome isn't installed, opening Gemini in your default browser.")

    def test_04_prompt_clipboard_undo_and_no_autotype(self):
        clip_box = {"val": "original clipboard text"}

        def fake_paste():
            return clip_box["val"]

        def fake_copy(txt):
            clip_box["val"] = txt

        spoken = []
        with patch.object(og_mod, "_launch_installed_app", return_value=False), \
             patch.object(og_mod, "find_chrome_executable", return_value=r"C:\Chrome\chrome.exe"), \
             patch.object(og_mod, "_launch_chrome_url"), \
             patch.object(og_mod, "wait_for_window", return_value="Gemini - Chrome"), \
             patch("pyperclip.paste", side_effect=fake_paste), \
             patch("pyperclip.copy", side_effect=fake_copy):
            res = og_mod.open_gemini(prompt="Explain attention heads", speak_fn=spoken.append)

        self.assertTrue(res["clipboard_saved"])
        self.assertEqual(clip_box["val"], "Explain attention heads")
        self.assertIn("Paste it with Ctrl+V.", spoken)

        # Undo restores previous clipboard afterwards
        with patch("pyperclip.copy", side_effect=fake_copy):
            ok, _ = get_undo_stack().undo_last()
        self.assertTrue(ok)
        self.assertEqual(clip_box["val"], "original clipboard text")

    def test_05_fast_paths_tier_t1_env_config_and_open_chrome_preserved(self):
        # Fast path voice commands (zero LLM) + tier T1
        for cmd, expected_prompt in (
            ("open gemini", None),
            ("open ai", None),
            ("open claude", None),
            ("ask gemini what is QUIC", "what is QUIC"),
            ("ask claude summarize tokio", "summarize tokio"),
        ):
            fp = try_fast_path(cmd)
            self.assertIsNotNone(fp, f"Fast path missed: {cmd}")
            self.assertEqual(fp["kind"], "action")
            self.assertEqual(fp["result"].tool, "open_gemini")
            self.assertEqual(fp["result"].params.get("prompt"), expected_prompt)
            tier, _ = get_tool_tier("open_gemini", fp["result"].params)
            self.assertEqual(tier, RiskTier.T1)

        # "open chrome" and "open notepad" still resolve cleanly to open_app!
        fp_chrome = try_fast_path("open chrome")
        self.assertIsNotNone(fp_chrome)
        self.assertEqual(fp_chrome["result"].tool, "open_app")
        self.assertEqual(fp_chrome["result"].params["app_name"], "chrome")

        fp_np = try_fast_path("open notepad")
        self.assertIsNotNone(fp_np)
        self.assertEqual(fp_np["result"].tool, "open_app")

        # Configurable .env BUDDHA_AI_APP
        with patch.dict(os.environ, {"BUDDHA_AI_APP": "chatgpt"}):
            cfg = og_mod.get_ai_app_config()
            self.assertEqual(cfg["label"], "ChatGPT")
            self.assertEqual(cfg["url"], "https://chatgpt.com")

        # Typed CLI end-to-end simulation across missing app + missing Chrome
        reg = ToolsRegistry()
        self.assertIn("open_gemini", reg.list_tools())
        with patch.object(og_mod, "_launch_installed_app", return_value=False), \
             patch.object(og_mod, "find_chrome_executable", return_value=None), \
             patch.object(og_mod, "_launch_default_browser"), \
             patch.object(og_mod, "wait_for_window", return_value="Gemini"):
            r_typed = typed_cli.run_typed_command("open claude", no_tts=True)
        self.assertEqual(r_typed["status"], "success")
        self.assertEqual(r_typed["tool"], "open_gemini")
        self.assertIn("Chrome isn't installed", r_typed["response"])

        # Anthropic API code in Brain/router.py remains intact
        router_src = (Path(__file__).resolve().parent.parent / "Brain" / "router.py").read_text(encoding="utf-8")
        self.assertIn("api.anthropic.com", router_src)


if __name__ == "__main__":
    unittest.main()
