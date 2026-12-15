import asyncio
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from Brain.compactor import compact_messages, recover_session_state
from Brain.hud_events import get_hud_bus
from Brain.intent_router import IntentRouter
from Brain.llm_provider import TwoSlotLLMProvider
from Brain.macro_store import MacroStore
from Brain.rag_engine import HybridRAGStore
from Brain.reflection_agent import ReflectionAgent, is_user_correction


class TestPhaseBBrain(unittest.TestCase):
    def test_01_two_slot_failover_active_slot_and_cost_telemetry(self):
        provider = TwoSlotLLMProvider()
        provider._breaker = provider._breaker.__class__()
        bus = get_hud_bus()

        def fail_cloud_hit_ollama(prov, model, msgs, **kwargs):
            if prov != "ollama":
                raise RuntimeError("HTTP 429 rate limit exhausted")
            return "Ollama local response worked smoothly.", ""

        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "AIzaFakeKey1234567890",
                    "GEMINI_MODEL_FAST": "gemini-2.5-flash",
                    "BUDDHA_PROVIDER_ORDER": "gemini,ollama",
                },
                clear=False,
            ),
            patch.object(TwoSlotLLMProvider, "auto_detect_ollama_models", return_value=["qwen3:4b"]),
            patch.object(provider, "_provider_has_credentials", side_effect=lambda p: p in ("gemini", "ollama")),
            patch.object(provider, "_call_provider", side_effect=fail_cloud_hit_ollama),
        ):
            res = provider.chat(
                [{"role": "user", "content": "check status"}],
                allow_ollama_fallback=True,
                escalate_on_failure=False,
            )

        self.assertEqual(res.provider, "ollama")
        self.assertEqual(res.model, "qwen3:4b")
        snap_hud = bus.get_snapshot()["hud"]
        self.assertEqual(snap_hud["active_slot"], "local")
        self.assertIn("ACTIVE SLOT: LOCAL", snap_hud["ticker"])
        self.assertGreater(provider._last_model_used["total_tokens"], 0)
        self.assertGreater(provider._last_model_used["estimated_cost_saved_usd"], 0.0)
        self.assertGreaterEqual(provider._last_model_used["latency_ms"], 1)

    def test_02_macro_shortcut_learning_and_sub_20ms_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "beo_memory.db")
            ms = MacroStore(db_path=db)
            ms.record_last_workflow(
                "standup prep",
                [
                    {"tool": "get_time", "params": {}},
                    {"tool": "get_battery", "params": {}},
                ],
            )
            saved = ms.save_last_workflow_as("standup prep")
            self.assertIsNotNone(saved)

            t0 = time.perf_counter()
            hit = ms.match("hey beo standup prep")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertIsNotNone(hit)
            self.assertLess(elapsed_ms, 20.0)

            executed = []
            out = ms.replay(hit, lambda step: (executed.append(step["tool"]), {"status": "success", "tool": step["tool"]})[1])
            self.assertTrue(out["zero_llm"])
            self.assertEqual(executed, ["get_time", "get_battery"])
            ms.close()

        # Verify IntentRouter sets active_slot = "fast_path" cleanly on Tier-0 regex
        router = IntentRouter()
        with patch("Brain.intent_router.speak_async"):
            r_fp = router.process("what time is it")
        self.assertEqual(r_fp["status"], "success")
        self.assertEqual(get_hud_bus().get_snapshot()["hud"]["active_slot"], "fast_path")
        self.assertIn("FAST_PATH", get_hud_bus().get_snapshot()["hud"]["ticker"])

    def test_03_hybrid_bm25_vector_mmr_and_document_ingestion(self):
        with tempfile.TemporaryDirectory() as tmp:
            kb_dir = Path(tmp) / "kb"
            kb_dir.mkdir()
            (kb_dir / "architecture.md").write_text(
                "Beo uses SQLite WAL FTS5 BM25 combined with dense cosine similarity and MMR re-ranking.",
                encoding="utf-8",
            )
            (kb_dir / "architecture_dup.md").write_text(
                "Beo uses SQLite WAL FTS5 BM25 combined with dense cosine similarity and MMR diversity.",
                encoding="utf-8",
            )
            (kb_dir / "audio.md").write_text(
                "Silero VAD ONNX endpointing runs on 16kHz mono sounddevice capture before faster-whisper.",
                encoding="utf-8",
            )

            rag = HybridRAGStore(db_path=str(Path(tmp) / "beo_memory.db"))
            chunks = rag.ingest_directory(kb_dir)
            self.assertGreaterEqual(chunks, 3)

            hits = rag.hybrid_search("SQLite FTS5 BM25 MMR Silero VAD", top_k=3, lambda_mmr=0.55)
            self.assertEqual(len(hits), 3)
            srcs = [h["source"] for h in hits]
            self.assertTrue("architecture.md" in srcs or "architecture_dup.md" in srcs)
            self.assertIn("audio.md", srcs)
            rag.close()

    def test_04_all_3_compaction_stages_and_startup_recovery(self):
        fpath = r"E:\Jarvis\buddha\Brain\llm_provider.py"
        uuid_v = "550e8400-e29b-41d4-a716-446655440000"
        url_v = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        err_v = "TimeoutError: upstream 429"

        msgs = [
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": f"Inspect {fpath} request={uuid_v}"},
            {"role": "tool", "content": f"Endpoint {url_v} error {err_v} " + ("payload " * 260)},
            {"role": "assistant", "content": "Investigating logs " + ("detail " * 180)},
            {"role": "user", "content": "Recent 1"},
            {"role": "assistant", "content": "Recent 2"},
            {"role": "user", "content": "Recent 3"},
            {"role": "assistant", "content": "Recent 4"},
        ]

        # Stage 1 preserves exact paths/UUIDs/URLs/errors even if LLM summary omitted them
        c1, s1 = compact_messages(msgs, summary_fn=lambda _t: "Fixed provider retry.", token_budget=420, keep_recent=4)
        self.assertEqual(s1, 1)
        txt1 = "\n".join(m["content"] for m in c1)
        self.assertIn(fpath, txt1)
        self.assertIn(uuid_v, txt1)
        self.assertIn(url_v, txt1)
        self.assertIn("TimeoutError", txt1)

        # Stage 2 strips oversized tool payloads when Stage 1 exceeds budget
        attempt = {"n": 0}

        def stage2_sum(_t):
            attempt["n"] += 1
            if attempt["n"] == 1:
                return "oversized " * 400
            return "Compact summary after tool strip."

        c2, s2 = compact_messages(msgs, summary_fn=stage2_sum, token_budget=360, keep_recent=4)
        self.assertEqual(s2, 2)
        self.assertTrue(any("Compact summary after tool strip." in m["content"] for m in c2))

        # Stage 3 deterministic fallback works completely offline without crashing
        c3, s3 = compact_messages(msgs, summary_fn=None, token_budget=320, keep_recent=4)
        self.assertEqual(s3, 3)
        txt3 = "\n".join(m["content"] for m in c3)
        self.assertIn(fpath, txt3)
        self.assertIn(uuid_v, txt3)

        # Startup repair for orphaned tool calls
        broken = [
            {"role": "assistant", "content": "", "tool_calls": [{"id": "tc_orphan_1", "function": {"name": "shell"}}]},
            None,
        ]
        rec = recover_session_state(broken)
        self.assertEqual(rec["orphans_fixed"], 1)
        self.assertEqual(rec["malformed_dropped"], 1)
        self.assertEqual(rec["messages"][-1]["tool_call_id"], "tc_orphan_1")

    def test_05_async_reflection_agent_correction_and_prompt_injection(self):
        for phrase in ("that's wrong", "no, do it via Edge", "don't do that", "next time check Downloads"):
            self.assertTrue(is_user_correction(phrase), msg=f"Missed correction phrase: {phrase}")

        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "beo_memory.db")
            agent = ReflectionAgent(
                db_path=db,
                reflect_llm_fn=lambda _p: json.dumps(
                    {
                        "trigger": "browser open target",
                        "mistake": "Launched Chromium instead of Edge",
                        "fix": "Use Edge --app on Windows when opening Beo HUD",
                        "confidence": 0.93,
                    }
                ),
            )

            async def _run():
                task = asyncio.create_task(
                    agent.reflect_async(
                        "user_correction",
                        "No, do it using Edge --app next time",
                        "Launched Chromium",
                    )
                )
                return await task

            lesson = asyncio.run(_run())
            self.assertIsNotNone(lesson)
            self.assertGreaterEqual(lesson["confidence"], 0.9)

            injected = agent.format_lessons_prompt("open Beo HUD in browser")
            self.assertIn("<procedural_lessons>", injected)
            self.assertIn("Edge --app", injected)
            agent.close()


if __name__ == "__main__":
    unittest.main()
