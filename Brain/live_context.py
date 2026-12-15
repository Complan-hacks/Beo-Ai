"""Canonical 8-Second Live Awareness Loop & Telemetry interface (Prompt C3)."""

from Brain.live_awareness import (
    LiveAwarenessLoop,
    build_telemetry_payload,
    get_awareness_loop,
    get_foreground_window_title,
    open_telemetry_card,
)

__all__ = [
    "LiveAwarenessLoop",
    "build_telemetry_payload",
    "get_awareness_loop",
    "get_foreground_window_title",
    "open_telemetry_card",
]
