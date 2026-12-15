"""Canonical Hybrid BM25 + Vector + MMR RAG Engine interface (Prompt B)."""

from Brain.hybrid_rag import HybridRAGStore, default_embed_text, get_hybrid_rag

__all__ = ["HybridRAGStore", "default_embed_text", "get_hybrid_rag"]
