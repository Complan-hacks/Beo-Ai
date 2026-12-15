"""
3-Stage Progressive Context Compaction & Startup Session Recovery for Beo.

Stage 1: Chunked LLM summary explicitly preserving exact file paths, UUIDs, URLs, and error strings.
Stage 2: Strip oversized tool payloads and re-summarize if Stage 1 still exceeds budget or fails.
Stage 3: Deterministic token-budget truncation fallback (100% crash-proof offline).

Startup Recovery:
- Repairs orphaned assistant `tool_calls` (missing tool responses).
- Drops malformed non-dict/empty entries cleanly.
- Repairs corrupted JSON session checkpoints in `DATA/beo_memory.db` if present.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

_ROOT_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_DB_PATH = str(_ROOT_DIR / "DATA" / "beo_memory.db")

_URL_RE = re.compile(r"https?://[^\s\)\]>\"']+")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n\s]+\\)*[^\\/:*?\"<>|\r\n\s]+")
_POSIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9:/])/(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]+")
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_ERROR_RE = re.compile(
    r"\b(?:[A-Z][A-Za-z0-9]+(?:Error|Exception)|ENOENT|EACCES|ETIMEDOUT|HTTP\s+\d{3}|exit\s+code\s+\d+)\b[^\n]{0,80}"
)


def estimate_tokens(messages: List[Dict[str, Any]]) -> int:
    total_chars = 0
    for m in messages:
        if isinstance(m, dict):
            total_chars += len(str(m.get("content") or ""))
            if m.get("tool_calls"):
                total_chars += len(json.dumps(m.get("tool_calls"), default=str))
    return max(1, total_chars // 4) if total_chars else 0


def extract_critical_entities(text: str) -> List[str]:
    """Extract exact file paths, URLs, UUIDs, and error strings that summaries must preserve."""
    if not text:
        return []
    found: List[str] = []
    seen = set()
    for pat in (_URL_RE, _WIN_PATH_RE, _POSIX_PATH_RE, _UUID_RE, _ERROR_RE):
        for m in pat.findall(text):
            val = m.strip().rstrip(".,;")
            if val and val not in seen:
                seen.add(val)
                found.append(val)
    return found


def _append_missing_entities(summary: str, entities: List[str], max_entities: int = 16) -> str:
    missing = [e for e in entities[:max_entities] if e not in summary]
    if not missing:
        return summary
    return f"{summary.rstrip()}\n[Preserved Artifacts: {', '.join(missing)}]"


def _strip_oversized_tool_payloads(messages: List[Dict[str, Any]], max_chars: int = 240) -> List[Dict[str, Any]]:
    cleaned: List[Dict[str, Any]] = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        item = dict(m)
        role = str(item.get("role") or "user")
        content = str(item.get("content") or "")
        if role == "tool" and len(content) > max_chars:
            entities = extract_critical_entities(content)
            tail = f" | Artifacts: {', '.join(entities[:4])}" if entities else ""
            item["content"] = f"{content[:max_chars]}... [stripped {len(content) - max_chars} chars{tail}]"
        elif len(content) > max_chars * 3 and "```" in content:
            entities = extract_critical_entities(content)
            tail = f" | Artifacts: {', '.join(entities[:4])}" if entities else ""
            item["content"] = f"{content[:max_chars * 2]}... [code payload stripped{tail}]"
        cleaned.append(item)
    return cleaned


def _deterministic_summary(messages: List[Dict[str, Any]], max_chars: int = 1200) -> str:
    lines: List[str] = []
    all_entities: List[str] = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        role = m.get("role", "user")
        content = str(m.get("content") or "").strip()
        if not content:
            continue
        for ent in extract_critical_entities(content):
            if ent not in all_entities:
                all_entities.append(ent)
        snippet = re.sub(r"\s+", " ", content)[:120]
        lines.append(f"- {role}: {snippet}")

    body = "\n".join(lines[-10:])
    if all_entities:
        body = f"{body}\n[Preserved Artifacts: {', '.join(all_entities[:16])}]"
    if len(body) > max_chars:
        # Keep the artifacts suffix intact while trimming older bullet lines
        marker = body.rfind("[Preserved Artifacts:")
        if marker != -1:
            artifacts_part = body[marker:]
            keep_body = max(120, max_chars - len(artifacts_part) - 8)
            body = f"{body[:keep_body].rstrip()}...\n{artifacts_part}"
        else:
            body = body[:max_chars]
    return body


def compact_messages(
    messages: List[Dict[str, Any]],
    summary_fn: Optional[Callable[[str], str]] = None,
    token_budget: int = 3000,
    keep_recent: int = 6,
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Compact conversation history using 3-stage progression.
    Returns `(compacted_messages, stage_used)` where `stage_used` is `0` (not needed), `1`, `2`, or `3`.
    """
    if not messages or estimate_tokens(messages) <= token_budget or len(messages) <= keep_recent + 1:
        return list(messages), 0

    system_msgs = [m for m in messages if isinstance(m, dict) and m.get("role") == "system"]
    non_sys = [m for m in messages if isinstance(m, dict) and m.get("role") != "system"]
    if len(non_sys) <= keep_recent:
        return list(messages), 0

    older = non_sys[:-keep_recent]
    recent = non_sys[-keep_recent:]

    older_raw_text = "\n".join(f"{m.get('role', 'user')}: {m.get('content', '')}" for m in older)
    entities = extract_critical_entities(older_raw_text)

    if summary_fn is not None:
        # Stage 1: Chunked LLM summary preserving paths, UUIDs, URLs, and error strings
        try:
            prompt = (
                "Summarize the conversation turns concisely into bullet points.\n"
                "CRITICAL: Preserve ALL exact file paths, UUIDs, URLs, and error strings verbatim.\n\n"
                f"{older_raw_text[:8000]}"
            )
            s1 = (summary_fn(prompt) or "").strip()
            if s1:
                s1 = _append_missing_entities(s1, entities)
                candidate = system_msgs + [{"role": "system", "content": f"Conversation summary:\n{s1}"}] + recent
                if estimate_tokens(candidate) <= token_budget:
                    return candidate, 1
        except Exception:
            pass

        # Stage 2: Strip oversized tool payloads and re-summarize
        try:
            stripped_older = _strip_oversized_tool_payloads(older, max_chars=220)
            stripped_text = "\n".join(f"{m.get('role', 'user')}: {m.get('content', '')}" for m in stripped_older)
            prompt2 = (
                "Compact the stripped conversation turns into short bullets.\n"
                "CRITICAL: Keep exact file paths, UUIDs, URLs, and error strings.\n\n"
                f"{stripped_text[:5000]}"
            )
            s2 = (summary_fn(prompt2) or "").strip()
            if s2:
                s2 = _append_missing_entities(s2, entities)
                candidate2 = system_msgs + [{"role": "system", "content": f"Conversation summary (compacted):\n{s2}"}] + recent
                if estimate_tokens(candidate2) <= token_budget:
                    return candidate2, 2
        except Exception:
            pass

    # Stage 3: Deterministic token-budget truncation fallback (offline crash-proof)
    recent_tokens = estimate_tokens(system_msgs + recent)
    remaining_chars = max(240, (token_budget - recent_tokens) * 4)
    det_summary = _deterministic_summary(older, max_chars=remaining_chars)
    candidate3 = system_msgs + [{"role": "system", "content": f"Conversation summary (fallback):\n{det_summary}"}] + recent
    # If recent turns alone blow past budget, trim oldest recent turns deterministically
    while estimate_tokens(candidate3) > token_budget and len(recent) > 2:
        recent = recent[1:]
        candidate3 = system_msgs + [{"role": "system", "content": f"Conversation summary (fallback):\n{det_summary}"}] + recent
    return candidate3, 3


def recover_session_state(
    messages: Optional[List[Any]] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Startup/turn recovery:
    1. Repairs malformed message dicts and orphaned `tool_calls` (missing `role: tool` replies).
    2. Inspects `DATA/beo_memory.db` `session_checkpoints` table (if present) and repairs invalid JSON rows.
    """
    repaired_messages: List[Dict[str, Any]] = []
    orphans_fixed = 0
    malformed_dropped = 0

    if messages is not None:
        answered_tool_ids = {
            str(m.get("tool_call_id"))
            for m in messages
            if isinstance(m, dict) and m.get("role") == "tool" and m.get("tool_call_id")
        }
        for m in messages:
            if not isinstance(m, dict) or not m.get("role"):
                malformed_dropped += 1
                continue
            item = dict(m)
            if "content" not in item or item["content"] is None:
                item["content"] = ""
            repaired_messages.append(item)

            if item.get("role") == "assistant" and isinstance(item.get("tool_calls"), list):
                for idx, tc in enumerate(item["tool_calls"]):
                    if not isinstance(tc, dict):
                        continue
                    tc_id = str(tc.get("id") or f"recovered_call_{idx}")
                    if tc_id not in answered_tool_ids:
                        answered_tool_ids.add(tc_id)
                        orphans_fixed += 1
                        repaired_messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc_id,
                                "name": str((tc.get("function") or {}).get("name") or tc.get("name") or "tool"),
                                "content": "[Recovered: interrupted tool execution on prior session]",
                            }
                        )

    db_repaired = 0
    target_db = db_path or os.getenv("BEO_MEMORY_DB", _DEFAULT_DB_PATH)
    try:
        os.makedirs(os.path.dirname(target_db), exist_ok=True)
        conn = sqlite3.connect(target_db)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS session_checkpoints (
                session_id TEXT PRIMARY KEY,
                messages_json TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            );
            """
        )
        rows = conn.execute("SELECT session_id, messages_json FROM session_checkpoints").fetchall()
        for r in rows:
            try:
                parsed = json.loads(r["messages_json"] or "[]")
                if not isinstance(parsed, list):
                    raise ValueError("not a list")
            except Exception:
                conn.execute(
                    "UPDATE session_checkpoints SET messages_json = '[]' WHERE session_id = ?",
                    (r["session_id"],),
                )
                db_repaired += 1
        conn.commit()
        conn.close()
    except Exception:
        pass

    return {
        "messages": repaired_messages,
        "orphans_fixed": orphans_fixed,
        "malformed_dropped": malformed_dropped,
        "db_repaired": db_repaired,
    }
