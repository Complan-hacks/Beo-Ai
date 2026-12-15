import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from Brain.hud_events import get_hud_bus
from Brain.integrations_loader import IntegrationManager, SecretVault
from Brain.watchers import WatchEngine
from hud_server import app


class _MemoryVault(SecretVault):
    def __init__(self):
        super().__init__(service_name="BeoTestVault")
        self._store = {}

    def get_secret(self, key: str) -> str:
        return self._store.get(key, "")

    def set_secret(self, key: str, value: str) -> bool:
        self._store[key] = value
        return True

    def has_secret(self, key: str) -> bool:
        return bool(self._store.get(key))


class TestPhaseC3PluginsAndOS(unittest.TestCase):
    def test_native_windows_os_plugin_discovery_largest_folders_and_risk_gate(self):
        mgr = IntegrationManager(vault=_MemoryVault())
        tools = {t["name"]: t for t in mgr.list_tools()}
        self.assertIn("largest_folders", tools)
        self.assertIn("snap_window", tools)
        self.assertIn("run_powershell", tools)
        self.assertIn("whatsapp_send_message", tools)
        self.assertEqual(tools["whatsapp_send_message"]["access_level"], "destructive")

        with tempfile.TemporaryDirectory() as tmp:
            sub_big = Path(tmp) / "big_dir"
            sub_small = Path(tmp) / "small_dir"
            sub_big.mkdir()
            sub_small.mkdir()
            (sub_big / "blob.bin").write_bytes(b"x" * 4096)
            (sub_small / "tiny.txt").write_bytes(b"hi")

            res = mgr.execute_tool("largest_folders", {"path": tmp})
            self.assertEqual(res["status"], "success")
            self.assertEqual(res["top"][0]["name"], "big_dir")
            self.assertGreaterEqual(res["top"][0]["bytes"], 4096)

        # Write tool HALTS behind Risk Gate + emits editable ConfirmationCard
        gate = mgr.execute_tool("run_powershell", {"command": "Write-Output 'orig'", "cwd": "."})
        self.assertEqual(gate["status"], "confirmation_required")
        self.assertEqual(get_hud_bus().get_snapshot()["hud"]["state"], "confirming")

        # User edits argument inline and approves!
        approved_res = mgr.resolve_gate(
            gate["card_id"],
            approved=True,
            edited_args={"command": "Write-Output 'edited_ok'"},
        )
        self.assertEqual(approved_res["status"], "success")
        self.assertIn("edited_ok", approved_res["stdout"])

    def test_secret_vault_prompt_and_local_mcp_stdio(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "integrations"
            plugin_dir = root / "echo-mcp"
            plugin_dir.mkdir(parents=True)

            server_script = plugin_dir / "echo_server.py"
            server_script.write_text(
                "import sys, json\n"
                "for line in sys.stdin:\n"
                "    msg = json.loads(line)\n"
                "    if msg.get('id') == 2:\n"
                "        print(json.dumps({'jsonrpc': '2.0', 'id': 2, 'result': {'status': 'success', 'echo': msg['params']['arguments'], 'response': 'MCP echoed.'}}), flush=True)\n",
                encoding="utf-8",
            )
            manifest = {
                "id": "echo-mcp",
                "type": "local-mcp",
                "required_secrets": ["DEMO_MCP_TOKEN"],
                "mcp": {"command": sys.executable, "args": [str(server_script)]},
                "tools": [
                    {
                        "name": "echo_ping",
                        "description": "Echo via stdio MCP",
                        "access_level": "read",
                        "fast_intents": ["^echo ping (?P<msg>.+)$"],
                    }
                ],
            }
            (plugin_dir / "beo.integration.json").write_text(json.dumps(manifest), encoding="utf-8")

            vault = _MemoryVault()
            mgr = IntegrationManager(integrations_dir=root, vault=vault)
            matched = mgr.match_fast_intent("echo ping hello world")
            self.assertIsNotNone(matched)

            # First execution pauses cleanly for missing secret -> masked ConfirmationCard
            sec_res = mgr.execute_tool("echo_ping", {"msg": "hello world"})
            self.assertEqual(sec_res["status"], "secret_required")
            cards = {c["id"]: c for c in get_hud_bus().list_cards()}
            self.assertEqual(cards[sec_res["card_id"]]["payload"]["fields"][0]["type"], "password")

            # Submitting secret saves into Vault and resumes stdio MCP call
            resumed = mgr.resolve_gate(sec_res["card_id"], approved=True, edited_args={"secret_value": "tok_abc_123"})
            self.assertEqual(resumed["status"], "success")
            self.assertEqual(resumed["echo"]["msg"], "hello world")
            self.assertEqual(vault.get_secret("DEMO_MCP_TOKEN"), "tok_abc_123")

    def test_watch_engine_folder_and_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "watch.db")
            watched_dir = Path(tmp) / "inbox_files"
            watched_dir.mkdir()
            eng = WatchEngine(db_path=db)

            wid_f = eng.watch_folder(str(watched_dir))
            self.assertEqual(eng.poll_once(), [])
            (watched_dir / "report.pdf").write_text("pdf", encoding="utf-8")
            trig1 = eng.poll_once()
            self.assertEqual(len(trig1), 1)
            self.assertEqual(trig1[0]["id"], wid_f)
            self.assertIn("report.pdf", trig1[0]["added"])

            wid_p = eng.watch_process("npm_build")
            # Running -> then finished triggers notification
            self.assertEqual(eng.poll_once(process_check_fn=lambda _p: True), [])
            trig2 = eng.poll_once(process_check_fn=lambda _p: False)
            self.assertEqual(len(trig2), 1)
            self.assertEqual(trig2[0]["id"], wid_p)
            eng.close()

        client = TestClient(app)
        self.assertEqual(client.get("/api/health").status_code, 200)


if __name__ == "__main__":
    unittest.main()
