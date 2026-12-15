"""
Tier-0 Deterministic Macro Store & Shortcut Learner for Beo.

Stores repeatable multi-step tool workflows in `DATA/beo_memory.db` (`macros` table)
so future invocations match in <20ms and replay deterministically with zero LLM tokens.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

_ROOT_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_DB_PATH = str(_ROOT_DIR / "DATA" / "beo_memory.db")


def _normalize_phrase(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    # Strip polite wake/filler prefixes for macro matching
    cleaned = re.sub(r"^(?:hey\s+)?(?:beo|buddha|jarvis|please|run macro|macro)\s+", "", cleaned).strip()
    return cleaned


class MacroStore:
    """SQLite WAL-backed Tier-0 macro shortcut store (<20ms pattern match)."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or os.getenv("BEO_MEMORY_DB", _DEFAULT_DB_PATH)
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._cache: List[Dict[str, Any]] = []
        self._last_workflow: Optional[Dict[str, Any]] = None
        self._init_db()
        self._reload_cache()

    def _init_db(self) -> None:
        with self._lock:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS macros (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    trigger_phrase TEXT NOT NULL,
                    trigger_regex TEXT DEFAULT '',
                    steps_json TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    run_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    last_run_at TEXT DEFAULT ''
                );
                """
            )
            self._conn.commit()

    def _reload_cache(self) -> None:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM macros ORDER BY run_count DESC, id ASC").fetchall()
            loaded: List[Dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                try:
                    d["steps"] = json.loads(d.get("steps_json") or "[]")
                except Exception:
                    d["steps"] = []
                d["_norm_name"] = _normalize_phrase(d["name"])
                d["_norm_trigger"] = _normalize_phrase(d["trigger_phrase"])
                pat = None
                if d.get("trigger_regex"):
                    try:
                        pat = re.compile(d["trigger_regex"], re.IGNORECASE)
                    except re.error:
                        pat = None
                d["_compiled_regex"] = pat
                loaded.append(d)
            self._cache = loaded

    def save_macro(
        self,
        name: str,
        trigger_phrase: str,
        steps: List[Dict[str, Any]],
        description: str = "",
        trigger_regex: str = "",
    ) -> Dict[str, Any]:
        clean_name = re.sub(r"[^a-zA-Z0-9_\-\s]", "", (name or "").strip())[:64]
        if not clean_name:
            raise ValueError("Macro name cannot be empty")
        norm_trigger = _normalize_phrase(trigger_phrase or clean_name)
        now = datetime.now().isoformat(timespec="seconds")
        steps_json = json.dumps(steps or [], ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO macros (name, trigger_phrase, trigger_regex, steps_json, description, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    trigger_phrase = excluded.trigger_phrase,
                    trigger_regex = excluded.trigger_regex,
                    steps_json = excluded.steps_json,
                    description = excluded.description
                """,
                (clean_name, norm_trigger, trigger_regex.strip(), steps_json, description.strip(), now),
            )
            self._conn.commit()
            self._reload_cache()
        return self.get_macro(clean_name) or {"name": clean_name, "trigger_phrase": norm_trigger, "steps": steps}

    def get_macro(self, name: str) -> Optional[Dict[str, Any]]:
        target = _normalize_phrase(name)
        with self._lock:
            for m in self._cache:
                if m["_norm_name"] == target or m["name"].lower() == (name or "").strip().lower():
                    return dict(m)
        return None

    def list_macros(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {
                    "id": m["id"],
                    "name": m["name"],
                    "trigger_phrase": m["trigger_phrase"],
                    "steps_count": len(m["steps"]),
                    "steps": m["steps"],
                    "description": m["description"],
                    "run_count": m["run_count"],
                    "last_run_at": m["last_run_at"],
                }
                for m in self._cache
            ]

    def delete_macro(self, name: str) -> bool:
        target = _normalize_phrase(name)
        with self._lock:
            rows = self._conn.execute("SELECT id, name FROM macros").fetchall()
            victim_id = None
            for r in rows:
                if _normalize_phrase(r["name"]) == target or r["name"].lower() == (name or "").strip().lower():
                    victim_id = r["id"]
                    break
            if victim_id is None:
                return False
            self._conn.execute("DELETE FROM macros WHERE id = ?", (victim_id,))
            self._conn.commit()
            self._reload_cache()
            return True

    def match(self, user_input: str) -> Optional[Dict[str, Any]]:
        """In-memory fast match (<20ms, zero DB hit, zero LLM)."""
        raw = (user_input or "").strip()
        if not raw:
            return None
        norm = _normalize_phrase(raw)
        if not norm:
            return None
        with self._lock:
            for m in self._cache:
                pat = m.get("_compiled_regex")
                if pat and pat.search(raw):
                    return m
                if norm == m["_norm_trigger"] or norm == m["_norm_name"]:
                    return m
                if norm in (f"run {m['_norm_name']}", f"execute {m['_norm_name']}", f"start {m['_norm_name']}"):
                    return m
        return None

    def record_last_workflow(self, goal: str, steps: List[Dict[str, Any]]) -> None:
        if not steps:
            return
        with self._lock:
            self._last_workflow = {
                "goal": goal.strip(),
                "steps": list(steps),
                "captured_at": datetime.now().isoformat(timespec="seconds"),
            }

    def get_last_workflow(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return dict(self._last_workflow) if self._last_workflow else None

    def save_last_workflow_as(self, name: str, trigger_phrase: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            if not self._last_workflow or not self._last_workflow.get("steps"):
                return None
            wf = self._last_workflow
            return self.save_macro(
                name=name,
                trigger_phrase=trigger_phrase or name,
                steps=wf["steps"],
                description=f"Learned from: {wf.get('goal', '')[:120]}",
            )

    def replay(
        self,
        macro: Dict[str, Any],
        step_executor: Callable[[Dict[str, Any]], Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Execute macro steps sequentially through the deterministic executor (no LLM)."""
        t0 = time.perf_counter()
        results: List[Dict[str, Any]] = []
        all_ok = True
        for idx, step in enumerate(macro.get("steps") or [], 1):
            try:
                res = step_executor(step)
            except Exception as e:
                res = {"status": "error", "error": str(e), "response": str(e)}
            results.append({"step": idx, "tool": step.get("tool"), "result": res})
            if isinstance(res, dict) and res.get("status") == "error":
                all_ok = False
                break
            if isinstance(res, dict) and res.get("status") in ("approval_required", "queued_in_outbox"):
                # Stop safely so the user can approve the gated step
                break

        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self._conn.execute(
                "UPDATE macros SET run_count = run_count + 1, last_run_at = ? WHERE name = ?",
                (now, macro["name"]),
            )
            self._conn.commit()
            self._reload_cache()

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "status": "success" if all_ok else "partial",
            "macro": macro["name"],
            "steps_executed": len(results),
            "total_steps": len(macro.get("steps") or []),
            "elapsed_ms": elapsed_ms,
            "step_results": results,
            "zero_llm": True,
        }

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


_macro_store: Optional[MacroStore] = None
_macro_lock = threading.Lock()


def get_macro_store(db_path: Optional[str] = None) -> MacroStore:
    global _macro_store
    with _macro_lock:
        if _macro_store is None or (db_path and _macro_store.db_path != db_path):
            _macro_store = MacroStore(db_path=db_path)
        return _macro_store
