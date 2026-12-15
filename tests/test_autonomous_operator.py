import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import openpyxl

from Brain.context_graph import get_context_graph
from Brain.deep_research import deep_research_and_export
from Brain.hud_events import get_hud_bus
from Brain.integrations_loader import IntegrationManager, get_integration_manager
from Brain.policy import get_policy_state
from Brain.remote_bridge import RemoteBridgeService
from Brain.swarm_orchestrator import SwarmAgentSpec, SwarmOrchestrator
from Brain.tool_forge import forge_new_tool, validate_tool_python_ast


class TestAutonomousOperator(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        get_hud_bus().clear_cards()
        get_context_graph().clear()
        get_policy_state().clear_all()
        get_integration_manager().discover()

    def tearDown(self):
        get_hud_bus().clear_cards()
        get_context_graph().clear()
        get_integration_manager().discover()
        self.tmp.cleanup()

    def test_01_browser_operator_extraction_and_risk_gated_interact(self):
        im = get_integration_manager()
        tools = {t["name"]: t for t in im.list_tools()}
        self.assertIn("browser_navigate_and_extract", tools)
        self.assertIn("browser_interact", tools)
        self.assertEqual(tools["browser_navigate_and_extract"]["access_level"], "read")
        self.assertEqual(tools["browser_interact"]["access_level"], "write")

        # Test read extraction with Playwright runner hook + GlanceCard + Policy taint
        b_inst = im.tools["browser_navigate_and_extract"]["instance"]
        orig_runner = b_inst._runner_fn
        try:
            b_inst._runner_fn = lambda url, _p: {
                "status": "success",
                "url": url,
                "title": "Dashboard Example",
                "text": "Quarterly metrics table loaded cleanly.",
                "links": [{"text": "Docs", "href": f"{url}/docs"}],
                "tables": [[["Metric", "Value"], ["ARR", "$1.2M"]]],
                "screenshot_b64": "AQID",
            }
            ext = im.execute_tool("browser_navigate_and_extract", {"url": "https://example.com"}, approved=False)
            self.assertEqual(ext["status"], "success")
            self.assertEqual(ext["title"], "Dashboard Example")
            self.assertTrue(get_policy_state().is_tainted())
            cards = {c["id"]: c for c in get_hud_bus().list_cards()}
            self.assertIn("browser_operator_card", cards)
        finally:
            b_inst._runner_fn = orig_runner

        # Write interaction MUST require ConfirmationCard until approved
        gate = im.execute_tool("browser_interact", {"url": "https://example.com", "action": "submit", "selector": "#save"}, approved=False)
        self.assertEqual(gate["status"], "confirmation_required")
        i_inst = im.tools["browser_interact"]["instance"]
        orig_i = i_inst._interact_fn
        try:
            i_inst._interact_fn = lambda params, on_step: (
                on_step("Submitting form", "AQID"),
                {"status": "success", "url": params["url"], "title": "Saved"},
            )[1]
            res_ok = im.resolve_gate(gate["card_id"], approved=True)
            self.assertEqual(res_ok["status"], "success")
            self.assertEqual(res_ok["title"], "Saved")
        finally:
            i_inst._interact_fn = orig_i

    def test_02_tool_forge_ast_validation_and_hot_registration(self):
        ok_bad, _ = validate_tool_python_ast("import os\nos.remove('x')\nclass Bad(BaseTool): pass")
        self.assertFalse(ok_bad)

        forge_root = Path(self.tmp.name) / "integrations"
        forge_root.mkdir()
        im = get_integration_manager()
        orig_dir = im.integrations_dir
        try:
            gate = forge_new_tool(
                "Ping pong health check tool",
                tool_name="ping_pong_check",
                fast_intents=[r"^ping\s+pong\s+(?P<target>\w+)$"],
                integrations_dir=forge_root,
                approved=False,
            )
            self.assertEqual(gate["status"], "confirmation_required")
            res = im.resolve_gate(gate["card_id"], approved=True)
            self.assertEqual(res["status"], "success")
            self.assertEqual(res["tool_name"], "ping_pong_check")
            self.assertIn("ping_pong_check", im.tools)

            # Tier-0 fast intent matches hot-loaded tool without server restart
            matched = im.match_fast_intent("ping pong server")
            self.assertIsNotNone(matched)
            self.assertEqual(matched[0], "ping_pong_check")
            self.assertEqual(matched[1]["target"], "server")
        finally:
            im.integrations_dir = orig_dir
            im.discover()

    def test_03_deep_research_parallel_export_md_csv_xlsx_pdf(self):
        fake_search = lambda q, k: [{"title": f"Source for {q[:20]}", "url": f"https://example.com/{abs(hash(q)) % 999}", "snippet": f"Fact about {q}"}]
        fake_extract = lambda url: f"Detailed benchmark data extracted via Playwright from {url}."
        out_dir = Path(self.tmp.name) / "Beo_Outputs"

        for fmt in ("md", "csv", "xlsx", "pdf"):
            res = deep_research_and_export(
                "Edge AI Inference",
                fmt=fmt,
                output_dir=out_dir,
                subqueries=["q1", "q2", "q3", "q4"],
                search_fn=fake_search,
                extract_fn=fake_extract,
            )
            self.assertEqual(res["status"], "success")
            p = Path(res["file_path"])
            self.assertTrue(p.exists(), f"Missing {fmt} deliverable")
            if fmt == "xlsx":
                wb = openpyxl.load_workbook(str(p))
                self.assertIn("Summary", wb.sheetnames)
                self.assertIn("Sources", wb.sheetnames)
            elif fmt == "pdf":
                self.assertTrue(p.read_bytes().startswith(b"%PDF"))

        self.assertTrue(any(c["title"].startswith("RESEARCH //") for c in get_hud_bus().list_cards()))

    def test_04_devops_git_github_ssh_docker_schemas_and_risk_gate(self):
        im = get_integration_manager()
        tools = {t["name"]: t for t in im.list_tools()}
        for name, level in (
            ("git_status_diff", "read"),
            ("github_pr_issues", "read"),
            ("git_commit_and_push", "write"),
            ("ssh_exec_or_logs", "write"),
            ("docker_manage", "write"),
        ):
            self.assertIn(name, tools)
            self.assertEqual(tools[name]["access_level"], level)

        # Live git status check on repo root
        g_res = im.execute_tool("git_status_diff", {"repo": str(Path(__file__).resolve().parent.parent)}, approved=False)
        self.assertEqual(g_res["status"], "success")
        self.assertIn("glance_card", g_res)

        # Risk Gate blocks SSH & Docker mutations without approval
        ssh_gate = im.execute_tool("ssh_exec_or_logs", {"host": "10.0.0.5", "username": "ubuntu", "command": "uptime"}, approved=False)
        self.assertEqual(ssh_gate["status"], "confirmation_required")
        dk_gate = im.execute_tool("docker_manage", {"action": "restart", "container": "api"}, approved=False)
        self.assertEqual(dk_gate["status"], "confirmation_required")

    def test_05_swarm_orchestrator_parallel_typed_agents(self):
        runners = {
            "CoderAgent": lambda task, _p: {"status": "success", "response": f"Coded: {task}"},
            "ResearcherAgent": lambda task, _p: {"status": "success", "response": f"Researched: {task}"},
            "BrowserAgent": lambda task, _p: {"status": "success", "response": f"Extracted: {task}"},
            "CommsAgent": lambda task, _p: {"status": "success", "response": f"Drafted: {task}"},
        }
        orch = SwarmOrchestrator(runners=runners)
        specs = [
            SwarmAgentSpec("CoderAgent", "Check repo tests"),
            SwarmAgentSpec("ResearcherAgent", "Compare GPUs"),
            SwarmAgentSpec("BrowserAgent", "Extract pricing page"),
            SwarmAgentSpec("CommsAgent", "Draft team update"),
        ]
        res = orch.run_swarm("Ship v2 launch", specs=specs)
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["agents_count"], 4)
        cards = {c["id"]: c for c in get_hud_bus().list_cards()}
        self.assertIn("swarm_active_agents", cards)
        self.assertEqual(cards["swarm_active_agents"]["title"], "SWARM // ACTIVE AGENTS")
        self.assertEqual(len(cards["swarm_active_agents"]["payload"]["table"]["rows"]), 4)

    def test_06_remote_phone_bridge_auth_voice_snapshot_and_approval(self):
        seen_cmds = []
        im = get_integration_manager()
        gate_holder = {}

        def _fake_cmd(txt: str):
            seen_cmds.append(txt)
            if "deploy" in txt:
                g = im.execute_tool("docker_manage", {"action": "restart", "container": "web"}, approved=False)
                gate_holder["cid"] = g["card_id"]
                return g
            return {"status": "success", "response": f"Executed: {txt}"}

        bridge = RemoteBridgeService(
            command_fn=_fake_cmd,
            transcribe_fn=lambda _raw: "check git status",
            snapshot_fn=lambda: b"\x89PNG\r\n\x1a\nFAKEPNG",
        )
        with patch.dict(os.environ, {"TELEGRAM_ALLOWED_USER_IDS": "777001"}, clear=False):
            # Unauthorized rejected
            unauth = bridge.handle_incoming("telegram", "999999", text="open chrome")
            self.assertEqual(unauth["status"], "unauthorized")

            # Authorized voice note -> local transcribe -> executes
            v_res = bridge.handle_incoming("telegram", "777001", voice_bytes=b"OGG_FAKE")
            self.assertEqual(v_res["status"], "success")
            self.assertEqual(seen_cmds[-1], "check git status")

            # Authorized snapshot -> returns PNG bytes
            s_res = bridge.handle_incoming("telegram", "777001", text="/snap")
            self.assertEqual(s_res["action"], "snapshot")
            self.assertTrue(s_res["image_bytes"].startswith(b"\x89PNG"))

            # Risk-gated command -> returns inline Approve/Reject buttons, reject works remotely
            d_res = bridge.handle_incoming("telegram", "777001", text="deploy web container")
            self.assertEqual(d_res["status"], "confirmation_required")
            self.assertEqual(len(d_res["approval_buttons"]), 2)
            rej = bridge.handle_incoming("telegram", "777001", callback_data=d_res["approval_buttons"][1]["callback_data"])
            self.assertEqual(rej["status"], "cancelled")
