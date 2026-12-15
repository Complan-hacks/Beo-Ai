"""Canonical 3-Stage Context Compactor & Startup Recovery interface (Prompt B)."""

from Brain.compaction import (
    compact_messages,
    estimate_tokens,
    extract_critical_entities,
    recover_session_state,
)

__all__ = [
    "compact_messages",
    "estimate_tokens",
    "extract_critical_entities",
    "recover_session_state",
]
