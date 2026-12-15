"""
Hybrid BM25 (FTS5) + Dense Vector + Reciprocal Rank Fusion + MMR RAG Engine.

Backed by SQLite WAL (`DATA/beo_memory.db`):
- Sparse lexical retrieval via SQLite `FTS5` BM25 (`rag_chunks_fts`).
- Dense vector similarity via `sqlite-vec` (when installed) OR pure-NumPy float32 cosine
  similarity (Windows CPU-friendly default, zero heavy PyTorch dependencies).
- Reciprocal Rank Fusion (RRF) merges BM25 + vector rankings.
- Maximal Marginal Relevance (MMR) re-ranks top candidates for relevance AND diversity.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

_ROOT_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_DB_PATH = str(_ROOT_DIR / "DATA" / "beo_memory.db")
_DEFAULT_DIM = 256

try:
    import sqlite_vec  # type: ignore
    SQLITE_VEC_AVAILABLE = True
except ImportError:
    sqlite_vec = None
    SQLITE_VEC_AVAILABLE = False


def _tokenize_terms(text: str) -> List[str]:
    return re.findall(r"[a-zA-Z0-9_]{2,}", (text or "").lower())


def default_embed_text(text: str, dim: int = _DEFAULT_DIM) -> np.ndarray:
    """
    Lightweight CPU-only deterministic feature-hashing + char-trigram embedding.
    Normalized L2 unit vector in float32 — runs in <0.3ms with zero external models.
    """
    vec = np.zeros(dim, dtype=np.float32)
    raw = (text or "").lower().strip()
    if not raw:
        return vec

    tokens = _tokenize_terms(raw)
    # Word unigrams + bigrams (weighted higher for semantic matches)
    for tok in tokens:
        h = int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest(), "little")
        idx = h % dim
        sign = 1.0 if ((h >> 1) & 1) == 0 else -1.0
        vec[idx] += sign * 2.0

    for a, b in zip(tokens, tokens[1:]):
        bg = f"{a}_{b}"
        h = int.from_bytes(hashlib.blake2b(bg.encode("utf-8"), digest_size=8).digest(), "little")
        idx = h % dim
        sign = 1.0 if ((h >> 2) & 1) == 0 else -1.0
        vec[idx] += sign * 1.4

    # Character trigrams for morphological / fuzzy typo resilience
    compact = re.sub(r"\s+", " ", raw)
    for i in range(max(0, len(compact) - 2)):
        tri = compact[i : i + 3]
        h = int.from_bytes(hashlib.blake2b(tri.encode("utf-8"), digest_size=8).digest(), "little")
        idx = h % dim
        sign = 1.0 if ((h >> 3) & 1) == 0 else -1.0
        vec[idx] += sign * 0.4

    norm = float(np.linalg.norm(vec))
    if norm > 1e-9:
        vec /= norm
    return vec


def chunk_text(text: str, chunk_size: int = 500, overlap: int = 80) -> List[str]:
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]
    chunks: List[str] = []
    start = 0
    step = max(50, chunk_size - max(0, overlap))
    while start < len(cleaned):
        end = start + chunk_size
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(cleaned):
            break
        start += step
    return chunks


def _build_fts_query(query: str) -> str:
    tokens = _tokenize_terms(query)
    if not tokens:
        return ""
    unique: List[str] = []
    seen = set()
    for t in tokens:
        if t not in seen:
            seen.add(t)
            unique.append(f'"{t}"')
    return " OR ".join(unique[:16])


class HybridRAGStore:
    """SQLite WAL Hybrid BM25 + Vector + RRF + MMR retrieval store."""

    def __init__(
        self,
        db_path: Optional[str] = None,
        embed_fn: Optional[Callable[[str], np.ndarray]] = None,
        dim: int = _DEFAULT_DIM,
    ):
        self.db_path = db_path or os.getenv("BEO_MEMORY_DB", _DEFAULT_DB_PATH)
        self.dim = dim
        self._embed_fn = embed_fn or (lambda txt: default_embed_text(txt, dim=self.dim))
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._last_trace: Dict[str, Any] = {}
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL;")
            if SQLITE_VEC_AVAILABLE and sqlite_vec is not None:
                try:
                    self._conn.enable_load_extension(True)
                    sqlite_vec.load(self._conn)
                    self._conn.enable_load_extension(False)
                except Exception:
                    pass

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rag_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL DEFAULT 0,
                    content TEXT NOT NULL,
                    metadata_json TEXT DEFAULT '{}',
                    embedding_blob BLOB NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_rag_doc_id ON rag_chunks(doc_id);")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_rag_source ON rag_chunks(source);")
            self._conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS rag_chunks_fts USING fts5(
                    content,
                    source,
                    content='rag_chunks',
                    content_rowid='id'
                );
                """
            )
            self._conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS rag_chunks_ai AFTER INSERT ON rag_chunks BEGIN
                    INSERT INTO rag_chunks_fts(rowid, content, source)
                    VALUES (new.id, new.content, new.source);
                END;
                """
            )
            self._conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS rag_chunks_ad AFTER DELETE ON rag_chunks BEGIN
                    INSERT INTO rag_chunks_fts(rag_chunks_fts, rowid, content, source)
                    VALUES ('delete', old.id, old.content, old.source);
                END;
                """
            )
            self._conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS rag_chunks_au AFTER UPDATE ON rag_chunks BEGIN
                    INSERT INTO rag_chunks_fts(rag_chunks_fts, rowid, content, source)
                    VALUES ('delete', old.id, old.content, old.source);
                    INSERT INTO rag_chunks_fts(rowid, content, source)
                    VALUES (new.id, new.content, new.source);
                END;
                """
            )
            self._conn.commit()

    def _embed(self, text: str) -> np.ndarray:
        vec = np.asarray(self._embed_fn(text), dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vec))
        if norm > 1e-9:
            vec = vec / norm
        return vec

    def index_document(
        self,
        source: str,
        text: str,
        doc_id: Optional[str] = None,
        chunk_size: int = 500,
        overlap: int = 80,
        metadata: Optional[Dict[str, Any]] = None,
        replace_existing: bool = True,
    ) -> int:
        doc_key = doc_id or hashlib.sha1(source.encode("utf-8")).hexdigest()[:16]
        pieces = chunk_text(text, chunk_size=chunk_size, overlap=overlap)
        now = datetime.now().isoformat(timespec="seconds")
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        with self._lock:
            if replace_existing:
                self._conn.execute("DELETE FROM rag_chunks WHERE doc_id = ?", (doc_key,))
            inserted = 0
            for idx, piece in enumerate(pieces):
                emb = self._embed(piece)
                self._conn.execute(
                    """
                    INSERT INTO rag_chunks (doc_id, source, chunk_index, content, metadata_json, embedding_blob, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (doc_key, source, idx, piece, meta_json, emb.tobytes(), now),
                )
                inserted += 1
            self._conn.commit()
        return inserted

    def hybrid_search(
        self,
        query: str,
        top_k: int = 5,
        candidate_pool: int = 24,
        lambda_mmr: float = 0.7,
        rrf_k: int = 60,
        source_filter: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Retrieve chunks using FTS5 BM25 + dense vector cosine + RRF fusion + MMR diversity re-ranking.
        """
        q = (query or "").strip()
        if not q or top_k <= 0:
            return []

        q_vec = self._embed(q)
        fts_query = _build_fts_query(q)

        with self._lock:
            # 1. Sparse BM25 FTS5 ranking
            bm25_ranks: Dict[int, int] = {}
            if fts_query:
                try:
                    if source_filter:
                        rows = self._conn.execute(
                            """
                            SELECT c.id, bm25(rag_chunks_fts) AS rank_score
                            FROM rag_chunks_fts f
                            JOIN rag_chunks c ON c.id = f.rowid
                            WHERE rag_chunks_fts MATCH ? AND c.source LIKE ?
                            ORDER BY rank_score ASC
                            LIMIT ?
                            """,
                            (fts_query, f"%{source_filter}%", candidate_pool),
                        ).fetchall()
                    else:
                        rows = self._conn.execute(
                            """
                            SELECT rowid AS id, bm25(rag_chunks_fts) AS rank_score
                            FROM rag_chunks_fts
                            WHERE rag_chunks_fts MATCH ?
                            ORDER BY rank_score ASC
                            LIMIT ?
                            """,
                            (fts_query, candidate_pool),
                        ).fetchall()
                    for r_idx, row in enumerate(rows, 1):
                        bm25_ranks[int(row["id"])] = r_idx
                except sqlite3.OperationalError:
                    bm25_ranks = {}

            # 2. Dense vector cosine ranking (numpy WAL fetch)
            if source_filter:
                all_rows = self._conn.execute(
                    "SELECT id, doc_id, source, chunk_index, content, metadata_json, embedding_blob FROM rag_chunks WHERE source LIKE ?",
                    (f"%{source_filter}%",),
                ).fetchall()
            else:
                all_rows = self._conn.execute(
                    "SELECT id, doc_id, source, chunk_index, content, metadata_json, embedding_blob FROM rag_chunks"
                ).fetchall()

        if not all_rows:
            self._last_trace = {"query": q, "bm25_hits": 0, "vec_hits": 0, "returned": []}
            return []

        chunks_by_id: Dict[int, Dict[str, Any]] = {}
        vecs_by_id: Dict[int, np.ndarray] = {}
        cos_scores: List[Tuple[float, int]] = []

        for row in all_rows:
            cid = int(row["id"])
            vec = np.frombuffer(row["embedding_blob"], dtype=np.float32)
            if vec.shape[0] != q_vec.shape[0]:
                vec = self._embed(row["content"])
            sim = float(np.dot(q_vec, vec))
            cos_scores.append((sim, cid))
            vecs_by_id[cid] = vec
            try:
                meta = json.loads(row["metadata_json"] or "{}")
            except Exception:
                meta = {}
            chunks_by_id[cid] = {
                "id": cid,
                "doc_id": row["doc_id"],
                "source": row["source"],
                "chunk_index": row["chunk_index"],
                "content": row["content"],
                "metadata": meta,
                "cosine_sim": round(sim, 4),
            }

        cos_scores.sort(key=lambda x: x[0], reverse=True)
        vec_ranks: Dict[int, int] = {cid: idx for idx, (_, cid) in enumerate(cos_scores[:candidate_pool], 1)}

        # 3. Reciprocal Rank Fusion (RRF)
        pool_ids = set(bm25_ranks.keys()) | set(vec_ranks.keys())
        rrf_scores: Dict[int, float] = {}
        for cid in pool_ids:
            score = 0.0
            if cid in bm25_ranks:
                score += 1.0 / (rrf_k + bm25_ranks[cid])
            if cid in vec_ranks:
                score += 1.0 / (rrf_k + vec_ranks[cid])
            rrf_scores[cid] = score

        # Normalize RRF scores into [0, 1] for MMR trade-off
        max_rrf = max(rrf_scores.values()) if rrf_scores else 1.0
        norm_rel: Dict[int, float] = {cid: (sc / max_rrf if max_rrf > 0 else 0.0) for cid, sc in rrf_scores.items()}

        # 4. Maximal Marginal Relevance (MMR)
        remaining = sorted(pool_ids, key=lambda cid: norm_rel[cid], reverse=True)[:candidate_pool]
        selected_ids: List[int] = []
        while remaining and len(selected_ids) < top_k:
            best_cid = None
            best_mmr = -math.inf
            for cid in remaining:
                rel = norm_rel[cid]
                if not selected_ids:
                    redundancy = 0.0
                else:
                    cand_vec = vecs_by_id[cid]
                    redundancy = max(float(np.dot(cand_vec, vecs_by_id[sid])) for sid in selected_ids)
                mmr = (lambda_mmr * rel) - ((1.0 - lambda_mmr) * redundancy)
                if mmr > best_mmr:
                    best_mmr = mmr
                    best_cid = cid
            if best_cid is None:
                break
            selected_ids.append(best_cid)
            remaining.remove(best_cid)

        results: List[Dict[str, Any]] = []
        for cid in selected_ids:
            item = dict(chunks_by_id[cid])
            item["bm25_rank"] = bm25_ranks.get(cid)
            item["vec_rank"] = vec_ranks.get(cid)
            item["rrf_score"] = round(rrf_scores[cid], 6)
            results.append(item)

        self._last_trace = {
            "query": q,
            "bm25_hits": len(bm25_ranks),
            "vec_pool": len(all_rows),
            "lambda_mmr": lambda_mmr,
            "returned": [
                {"source": r["source"], "chunk_index": r["chunk_index"], "rrf": r["rrf_score"], "cos": r["cosine_sim"]}
                for r in results
            ],
        }
        return results

    def format_context(self, query: str, top_k: int = 4) -> str:
        hits = self.hybrid_search(query, top_k=top_k)
        if not hits:
            return ""
        lines = ["KNOWLEDGE CONTEXT (Hybrid RAG):"]
        for h in hits:
            lines.append(f"- [{h['source']}#{h['chunk_index']}] {h['content'][:320]}")
        return "\n".join(lines)

    def get_last_trace(self) -> Dict[str, Any]:
        return dict(self._last_trace)

    def count_chunks(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM rag_chunks").fetchone()
            return int(row["c"]) if row else 0

    def ingest_file(self, file_path: str | Path) -> int:
        """Ingest a text, markdown, code, JSON, or PDF file into Hybrid BM25+Vector storage."""
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            return 0
        ext = p.suffix.lower()
        text = ""
        if ext == ".pdf":
            try:
                import pdfplumber  # type: ignore
                pages = []
                with pdfplumber.open(str(p)) as pdf:
                    for page in pdf.pages:
                        t = page.extract_text() or ""
                        if t.strip():
                            pages.append(t.strip())
                text = "\n\n".join(pages)
            except Exception:
                text = ""
        elif ext in (".txt", ".md", ".py", ".json", ".yaml", ".yml", ".csv", ".log", ".gs"):
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                text = ""
        if not text.strip():
            return 0
        return self.index_document(source=p.name, doc_id=str(p.resolve()), text=text)

    def ingest_directory(self, dir_path: str | Path) -> int:
        """Recursively index supported documents inside a knowledge-base directory."""
        root = Path(dir_path)
        if not root.exists() or not root.is_dir():
            return 0
        total_chunks = 0
        for fp in root.rglob("*"):
            if fp.is_file():
                total_chunks += self.ingest_file(fp)
        return total_chunks

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


_rag_store: Optional[HybridRAGStore] = None
_rag_lock = threading.Lock()


def get_hybrid_rag(db_path: Optional[str] = None) -> HybridRAGStore:
    global _rag_store
    with _rag_lock:
        if _rag_store is None or (db_path and _rag_store.db_path != db_path):
            _rag_store = HybridRAGStore(db_path=db_path)
        return _rag_store
