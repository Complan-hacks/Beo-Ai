"""Canonical Two-Slot Hybrid LLM Provider interface (Prompt B)."""

from __future__ import annotations

from Brain.router import (
    ModelRouter as TwoSlotLLMProvider,
    RoutedResponse,
    get_model_router as get_llm_provider,
)

__all__ = ["TwoSlotLLMProvider", "RoutedResponse", "get_llm_provider"]
