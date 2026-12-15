import asyncio
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from Brain.compaction import compact_messages, recover_session_state
from Brain.hud_events import get_hud_bus
from Brain.hybrid_rag import HybridRAGStore
from Brain.macros import MacroStore
from Brain.reflection import ReflectionAgent, is_user_correction
from Brain.router import ModelRouter


class TestPhaseBTwoSlotAndMacros(unittest.TestCase):
    def test_slot1_failover_to_slot2_updates_hud_pill(self):
        router = ModelRouter()
        router._breaker = router._breaker.__class__()
        bus = get_hud_bus()

        def fake_call(provider, model, messages, **kwargs):
            if provider != "ollama":
                raise RuntimeError("HTTP 429 rate limit")
            return "Local Ollama handled it cleanly.", ""

        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "AIzaFakeKeyForFailoverTest12345",
                    "GEMINI_MODEL_FAST": "gemini-2.5-flash",
                    "BUDDHA_PROVIDER_ORDER": "gemini,ollama",
                },
                clear=False,
            ),
            patch.object(ModelRouter, "auto_detect_ollama_models", return_value=["qwen3:4b"]),
            patch.object(router, "_provider_has_credentials", side_effect=lambda p: p in ("gemini", "ollama")),
            patch.object(router, "_call_provider", side_effect=fake_call),
        ):
            res = router.chat(
                [{"role": "user", "content": "hi"}],
                allow_ollama_fallback=True,
                escalate_on_failure=False,
            )

        self.assertEqual(res.provider, "ollama")
        self.assertEqual(res.model, "qwen3:4b")
        self.assertIn("Local Ollama", res.content)
        self.assertIn("Slot 2", bus.get_snapshot()["hud"]["model_slot"])

    def test_3tier_classification_and_macro_fast_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "beo_memory.db")
            macros = MacroStore(db_path=db)
            macros.save_macro(
                name="morning focus",
                trigger_phrase="start morning focus",
                steps=[
                    {"tool": "get_time", "params": {}},
                    {"tool": "get_weather", "params": {"city": "Delhi"}},
                ],
            )
            t0 = time.perf_counter()
            match = macros.match("Beo start morning focus")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertIsNotNone(match)
            self.assertLess(elapsed_ms, 20.0)

            called_tools = []

            def exec_step(step):
                called_tools.append(step["tool"])
                return {"status": "success", "tool": step["tool"]}

            replay = macros.replay(match, exec_step)
            self.assertTrue(replay["zero_llm"])
            self.assertEqual(called_tools, ["get_time", "get_weather"])
            macros.close()

            router = ModelRouter()
            self.assertEqual(router.classify_3tier("what time is it")["tier"], 0)
            self.assertEqual(router.classify_3tier("hello")["tier"], 1)
            self.assertEqual(
                router.classify_3tier("architect and plan a multi-step deployment pipeline")["tier"],
                2,
            )


class TestPhaseBHybridRAG(unittest.TestCase):
    def test_hybrid_bm25_vector_rrf_mmr_diversity(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "beo_memory.db")
            rag = HybridRAGStore(db_path=db)
            rag.index_document(
                "doc_a.md",
                "Rose AI spatial HUD uses neon crimson #FF1E56 glassmorphic cards and Three.js orb.",
            )
            rag.index_document(
                "doc_a_dup.md",
                "Rose AI spatial HUD uses neon crimson #FF1E56 glassmorphic cards and Three.js orb architecture.",
            )
            rag.index_document(
                "doc_b.md",
                "PyAudioWPatch captures WASAPI loopback system audio for Meeting Copilot mode on Windows.",
            )
            rag.index_document(
                "doc_c.md",
                "FastAPI WebSocket server streams audio_level telemetry and spatial HUD status updates.",
            )

            hits = rag.hybrid_search("spatial HUD neon crimson glassmorphic audio", top_k=3, lambda_mmr=0.55)
            self.assertEqual(len(hits), 3)
            sources = [h["source"] for h in hits]
            self.assertIn("doc_a.md", sources)
            self.assertTrue("doc_b.md" in sources or "doc_c.md" in sources)
            trace = rag.get_last_trace()
            self.assertGreaterEqual(trace["bm25_hits"], 1)
            self.assertEqual(len(trace["returned"]), 3)
            rag.close()


class TestPhaseBCompactionAndRecovery(unittest.TestCase):
    def test_3_stage_progressive_compaction_preserves_artifacts(self):
        uuid_val = "123e4567-e89b-12d3-a456-426614174000"
        url_val = "https://api.example.com/v2/deploy"
        path_val = r"E:\Jarvis\buddha\Brain\router.py"
        err_val = "RuntimeError: ConPTY pipe disconnected"

        messages = [
            {"role": "system", "content": "You are Beo."},
            {"role": "user", "content": f"Check file {path_val} and request {uuid_val}"},
            {"role": "tool", "content": f"Output log {url_val} failed with {err_val}. " + ("noise " * 250)},
            {"role": "assistant", "content": "Checking stack trace " + ("detail " * 180)},
            {"role": "user", "content": "Turn 3 " + ("word " * 120)},
            {"role": "assistant", "content": "Turn 4 ok"},
            {"role": "user", "content": "Turn 5"},
            {"role": "assistant", "content": "Turn 6"},
            {"role": "user", "content": "Turn 7"},
            {"role": "assistant", "content": "Turn 8"},
        ]

        # Stage 1 preserves entities even if LLM summary forgot them
        comp1, stage1 = compact_messages(
            messages,
            summary_fn=lambda _p: "Discussed deployment issue.",
            token_budget=400,
            keep_recent=4,
        )
        self.assertEqual(stage1, 1)
        joined1 = "\n".join(m["content"] for m in comp1)
        self.assertIn(path_val, joined1)
        self.assertIn(uuid_val, joined1)
        self.assertIn(url_val, joined1)
        self.assertIn("RuntimeError", joined1)

        # Stage 2 triggers when Stage 1 produces oversized text, stripping tool payloads
        calls = {"n": 0}

        def stage2_fn(_prompt):
            calls["n"] += 1
            if calls["n"] == 1:
                return "too long " * 500
            return "Compact summary after stripping tool logs."

        comp2, stage2 = compact_messages(messages, summary_fn=stage2_fn, token_budget=350, keep_recent=4)
        self.assertEqual(stage2, 2)
        self.assertTrue(any("Compact summary" in m["content"] for m in comp2))

        # Stage 3 offline deterministic fallback never crashes and stays within budget
        comp3, stage3 = compact_messages(messages, summary_fn=None, token_budget=320, keep_recent=4)
        self.assertEqual(stage3, 3)
        joined3 = "\n".join(m["content"] for m in comp3)
        self.assertIn(path_val, joined3)
        self.assertIn(uuid_val, joined3)

    def test_startup_recovery_repairs_orphans_and_corrupt_checkpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "beo_memory.db")
            conn = sqlite3.connect(db)
            conn.execute(
                "CREATE TABLE session_checkpoints (session_id TEXT PRIMARY KEY, messages_json TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            conn.execute("INSERT INTO session_checkpoints VALUES ('bad_sess', '{not-json', '2026-01-01')")
            conn.commit()
            conn.close()

            msgs = [
                {"role": "user", "content": "run script"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"id": "call_99", "function": {"name": "run_powershell"}}],
                },
                "malformed-non-dict",
            ]
            res = recover_session_state(msgs, db_path=db)
            self.assertEqual(res["orphans_fixed"], 1)
            self.assertEqual(res["malformed_dropped"], 1)
            self.assertEqual(res["db_repaired"], 1)
            self.assertEqual(res["messages"][-1]["role"], "tool")
            self.assertEqual(res["messages"][-1]["tool_call_id"], "call_99")


class TestPhaseBReflectionAgent(unittest.TestCase):
    def test_regex_gate_and_async_procedural_memory_injection(self):
        self.assertTrue(is_user_correction("That's wrong, don't use PowerShell for that."))
        self.assertTrue(is_user_correction("Next time check Downloads first."))
        self.assertFalse(is_user_correction("Open Spotify please"))

        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "beo_memory.db")
            agent = ReflectionAgent(
                db_path=db,
                reflect_llm_fn=lambda _p: json.dumps(
                    {
                        "trigger": "open spotify links",
                        "mistake": "Used Edge instead of Chrome profile",
                        "fix": "Always open Spotify playlists in Chrome",
                        "confidence": 0.91,
                    }
                ),
            )

            async def _run():
                lesson = await agent.reflect_async(
                    "user_correction",
                    "Don't do that, next time open Spotify in Chrome",
                    "Opened Edge instead",
                )
                return lesson

            out = asyncio.run(_run())
            self.assertIsNotNone(out)
            prompt_block = agent.format_lessons_prompt("spotify playlist")
            self.assertIn("<procedural_lessons>", prompt_block)
            self.assertIn("Chrome", prompt_block)
            agent.close()


if __name__ == "__main__":
    unittest.main()
