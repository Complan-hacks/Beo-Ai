"""
Async ReflectionAgent (Continuous Procedural Learning) for Beo.

Runs fire-and-forget via `asyncio.create_task` (or background daemon thread when
called from synchronous contexts) whenever:
- A tool execution returns an error, OR
- A lightweight regex gate detects a user correction ("that's wrong", "don't do that", "next time", ...).

Extracts structured `{trigger, mistake, fix, confidence}` lessons into SQLite WAL
`DATA/beo_memory.db` (`procedural_memory` table) and injects high-confidence lessons
into future LLM prompts.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

_ROOT_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_DB_PATH = str(_ROOT_DIR / "DATA" / "beo_memory.db")

_CORRECTION_REGEX = re.compile(
    r"\b(?:that(?:'s| is)\s+wrong|no,?\s+do\b|don'?t\s+do\s+that|do\s+not\s+do\s+that|"
    r"next\s+time|never\s+do\s+that|stop\s+doing|you\s+messed\s+up|"
    r"wrong\s+(?:tool|answer|file|contact)|actually\s+i\s+meant)\b",
    re.IGNORECASE,
)


def is_user_correction(text: str) -> bool:
    return bool(_CORRECTION_REGEX.search(text or ""))


def _extract_tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-zA-Z0-9_]{3,}", (text or "").lower()))


class ReflectionAgent:
    """Continuous procedural learning store + async extractor."""

    def __init__(
        self,
        db_path: Optional[str] = None,
        reflect_llm_fn: Optional[Callable[[str], str]] = None,
    ):
        self.db_path = db_path or os.getenv("BEO_MEMORY_DB", _DEFAULT_DB_PATH)
        self._reflect_llm_fn = reflect_llm_fn
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS procedural_memory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trigger TEXT NOT NULL,
                    mistake TEXT NOT NULL,
                    fix TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 0.75,
                    hits INTEGER NOT NULL DEFAULT 1,
                    source TEXT DEFAULT 'reflection',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def save_lesson(
        self,
        trigger: str,
        mistake: str,
        fix: str,
        confidence: float = 0.8,
        source: str = "reflection",
    ) -> int:
        trig = (trigger or "general").strip()[:160]
        err = (mistake or "").strip()[:300]
        sol = (fix or "").strip()[:300]
        conf = max(0.0, min(1.0, float(confidence)))
        if not sol:
            return -1
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            existing = self._conn.execute(
                "SELECT id, confidence, hits FROM procedural_memory WHERE trigger = ? AND fix = ?",
                (trig, sol),
            ).fetchone()
            if existing:
                new_conf = min(0.99, max(float(existing["confidence"]), conf) + 0.05)
                self._conn.execute(
                    "UPDATE procedural_memory SET confidence = ?, hits = hits + 1, updated_at = ? WHERE id = ?",
                    (new_conf, now, int(existing["id"])),
                )
                self._conn.commit()
                return int(existing["id"])

            cur = self._conn.execute(
                """
                INSERT INTO procedural_memory (trigger, mistake, fix, confidence, hits, source, created_at, updated_at)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?)
                """,
                (trig, err, sol, conf, source, now, now),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def _synthesize_lesson(
        self,
        event_kind: str,
        user_input: str,
        mistake_context: str,
        tool_name: str = "",
    ) -> Dict[str, Any]:
        # Optional LLM extraction (fast/standard tier)
        if self._reflect_llm_fn is not None:
            try:
                raw = self._reflect_llm_fn(
                    f"Extract a concise JSON lesson {{trigger, mistake, fix, confidence}} (0.0-1.0) "
                    f"from this {event_kind}:\nUser: {user_input[:240]}\nTool: {tool_name}\nDetails: {mistake_context[:400]}"
                )
                m = re.search(r"\{.*\}", raw or "", re.S)
                if m:
                    parsed = json.loads(m.group(0))
                    if parsed.get("fix"):
                        return {
                            "trigger": str(parsed.get("trigger") or tool_name or user_input[:60]),
                            "mistake": str(parsed.get("mistake") or mistake_context[:180]),
                            "fix": str(parsed["fix"]),
                            "confidence": float(parsed.get("confidence", 0.82)),
                        }
            except Exception:
                pass
        else:
            try:
                from Brain.router import get_model_router
                router = get_model_router()
                res = router.chat(
                    messages=[
                        {
                            "role": "system",
                            "content": "Return strict JSON only: {\"trigger\": str, \"mistake\": str, \"fix\": str, \"confidence\": float}.",
                        },
                        {
                            "role": "user",
                            "content": f"Event: {event_kind}\nTool: {tool_name}\nUser input: {user_input[:220]}\nContext: {mistake_context[:320]}",
                        },
                    ],
                    task_type="classification",
                    tier_override="fast",
                    temperature=0.1,
                    max_tokens=220,
                    escalate_on_failure=False,
                )
                if not res.error and res.content:
                    m = re.search(r"\{.*\}", res.content, re.S)
                    if m:
                        parsed = json.loads(m.group(0))
                        if parsed.get("fix"):
                            return {
                                "trigger": str(parsed.get("trigger") or tool_name or user_input[:60]),
                                "mistake": str(parsed.get("mistake") or mistake_context[:180]),
                                "fix": str(parsed["fix"]),
                                "confidence": float(parsed.get("confidence", 0.8)),
                            }
            except Exception:
                pass

        # Deterministic offline lesson fallback
        if tool_name:
            return {
                "trigger": f"tool:{tool_name}",
                "mistake": f"Tool `{tool_name}` failed: {mistake_context[:140]}",
                "fix": f"Validate preconditions/arguments before calling `{tool_name}` (error: {mistake_context[:100]}).",
                "confidence": 0.72,
            }
        return {
            "trigger": (user_input or "user correction")[:80],
            "mistake": mistake_context[:160] or "Previous response/action rejected by user",
            "fix": f"Follow user correction: {user_input[:200]}",
            "confidence": 0.85,
        }

    def reflect_sync(
        self,
        event_kind: str,
        user_input: str,
        mistake_context: str,
        tool_name: str = "",
    ) -> Optional[Dict[str, Any]]:
        lesson = self._synthesize_lesson(event_kind, user_input, mistake_context, tool_name=tool_name)
        row_id = self.save_lesson(
            trigger=lesson["trigger"],
            mistake=lesson["mistake"],
            fix=lesson["fix"],
            confidence=lesson["confidence"],
            source=event_kind,
        )
        if row_id <= 0:
            return None
        lesson["id"] = row_id
        try:
            from Brain.hud_events import get_hud_bus
            get_hud_bus().set_ticker(f"[Reflection] Learned fix for {lesson['trigger'][:40]}")
        except Exception:
            pass
        return lesson

    async def reflect_async(
        self,
        event_kind: str,
        user_input: str,
        mistake_context: str,
        tool_name: str = "",
    ) -> Optional[Dict[str, Any]]:
        return await asyncio.to_thread(
            self.reflect_sync, event_kind, user_input, mistake_context, tool_name
        )

    def dispatch_background(
        self,
        event_kind: str,
        user_input: str,
        mistake_context: str,
        tool_name: str = "",
    ) -> None:
        """Fire-and-forget via asyncio.create_task if a loop is active, else daemon thread."""
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.reflect_async(event_kind, user_input, mistake_context, tool_name))
            return
        except RuntimeError:
            pass
        threading.Thread(
            target=self.reflect_sync,
            args=(event_kind, user_input, mistake_context, tool_name),
            daemon=True,
        ).start()

    def maybe_reflect_interaction(
        self,
        user_input: str,
        result: Optional[Dict[str, Any]] = None,
        previous_assistant: str = "",
    ) -> bool:
        """Gate on tool errors OR regex-matched user corrections. Returns True if scheduled."""
        if isinstance(result, dict) and result.get("status") == "error":
            self.dispatch_background(
                event_kind="tool_error",
                user_input=user_input,
                mistake_context=str(result.get("error") or result.get("response") or "Tool error"),
                tool_name=str(result.get("tool") or ""),
            )
            return True
        if is_user_correction(user_input):
            self.dispatch_background(
                event_kind="user_correction",
                user_input=user_input,
                mistake_context=previous_assistant or str((result or {}).get("response") or ""),
                tool_name="",
            )
            return True
        return False

    def get_relevant_lessons(
        self,
        query: str = "",
        min_confidence: float = 0.65,
        limit: int = 4,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM procedural_memory
                WHERE confidence >= ?
                ORDER BY confidence DESC, hits DESC, id DESC
                LIMIT 40
                """,
                (float(min_confidence),),
            ).fetchall()
        if not rows:
            return []
        q_tokens = _extract_tokens(query)
        scored = []
        for r in rows:
            d = dict(r)
            overlap = 0
            if q_tokens:
                text_tokens = _extract_tokens(f"{d['trigger']} {d['mistake']} {d['fix']}")
                overlap = len(q_tokens & text_tokens)
            score = (overlap * 0.6) + float(d["confidence"]) + min(0.3, float(d["hits"]) * 0.03)
            scored.append((score, d))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [d for _, d in scored[:limit]]

    def format_lessons_prompt(self, query: str = "", min_confidence: float = 0.65, limit: int = 4) -> str:
        lessons = self.get_relevant_lessons(query=query, min_confidence=min_confidence, limit=limit)
        if not lessons:
            return ""
        lines = ["<procedural_lessons>"]
        for item in lessons:
            lines.append(f"- Trigger: {item['trigger']} | Avoid: {item['mistake']} | Instead: {item['fix']}")
        lines.append("</procedural_lessons>")
        return "\n".join(lines)

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


_reflection_agent: Optional[ReflectionAgent] = None
_reflection_lock = threading.Lock()


def get_reflection_agent(db_path: Optional[str] = None) -> ReflectionAgent:
    global _reflection_agent
    with _reflection_lock:
        if _reflection_agent is None or (db_path and _reflection_agent.db_path != db_path):
            _reflection_agent = ReflectionAgent(db_path=db_path)
        return _reflection_agent
