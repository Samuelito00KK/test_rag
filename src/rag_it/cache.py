"""Cache SQLite locale thread-safe con TTL ed eviction per embedding e risposte."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from rag_it.security import ensure_safe_index_file


@dataclass(frozen=True)
class RetrievedChunk:
    """Chunk recuperato con metadati e punteggi dettagliati di ricerca ibrida."""

    chunk_id: str
    source_file: str
    section: str
    chunk_index: int
    text: str
    rrf_score: float
    vector_score: float | None = None
    vector_rank: int | None = None
    bm25_score: float | None = None
    bm25_rank: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Converte il risultato in dizionario serializzabile in JSON."""
        return asdict(self)


def normalize_query_text(query: str) -> str:
    """Normalizza spazi e maiuscole per aumentare gli hit esatti in cache."""
    return " ".join(query.strip().lower().split())


class LocalCache:
    """Cache SQLite locale thread-safe con TTL ed eviction LRU-by-age."""

    def __init__(
        self,
        db_path: Path,
        *,
        ttl_seconds: int = 604800,
        max_entries: int = 1000,
    ) -> None:
        safe_path = ensure_safe_index_file(db_path.parent, db_path.name)
        self.db_path = safe_path
        self.ttl_seconds = max(60, ttl_seconds)
        self.max_entries = max(10, max_entries)
        self._lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS embedding_cache (
                    cache_key TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    normalized_query TEXT NOT NULL,
                    vector_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS answer_cache (
                    cache_key TEXT PRIMARY KEY,
                    index_version TEXT NOT NULL,
                    llm_provider TEXT NOT NULL,
                    llm_model TEXT NOT NULL,
                    top_k INTEGER NOT NULL,
                    normalized_query TEXT NOT NULL,
                    query_vector_json TEXT NOT NULL,
                    answer_text TEXT NOT NULL,
                    chunks_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )

    @staticmethod
    def _make_key(*parts: object) -> str:
        raw = "|".join(str(p) for p in parts)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _purge_expired_and_enforce_cap(
        self, conn: sqlite3.Connection, table: str, now: float
    ) -> None:
        cutoff = now - self.ttl_seconds
        conn.execute(f"DELETE FROM {table} WHERE created_at < ?", (cutoff,))
        count_row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        total = int(count_row[0]) if count_row else 0
        if total > self.max_entries:
            excess = total - self.max_entries
            conn.execute(
                f"""
                DELETE FROM {table}
                WHERE cache_key IN (
                    SELECT cache_key FROM {table}
                    ORDER BY created_at ASC
                    LIMIT ?
                )
                """,
                (excess,),
            )

    def get_query_embedding(
        self, provider: str, model: str, query: str
    ) -> np.ndarray | None:
        norm_q = normalize_query_text(query)
        key = self._make_key("emb", provider, model, norm_q)
        cutoff = time.time() - self.ttl_seconds
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT vector_json, created_at FROM embedding_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            if float(row[1]) < cutoff:
                conn.execute("DELETE FROM embedding_cache WHERE cache_key = ?", (key,))
                return None
        vec = json.loads(row[0])
        return np.array([vec], dtype=np.float32)

    def set_query_embedding(
        self, provider: str, model: str, query: str, vector: np.ndarray
    ) -> None:
        norm_q = normalize_query_text(query)
        key = self._make_key("emb", provider, model, norm_q)
        vec_list = vector.reshape(-1).tolist()
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO embedding_cache
                (cache_key, provider, model, normalized_query, vector_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (key, provider, model, norm_q, json.dumps(vec_list), now),
            )
            self._purge_expired_and_enforce_cap(conn, "embedding_cache", now)

    def get_answer(
        self,
        *,
        index_version: str,
        llm_provider: str,
        llm_model: str,
        top_k: int,
        query: str,
        query_vector: np.ndarray | None,
        similarity_threshold: float,
    ) -> tuple[str, list[RetrievedChunk]] | None:
        """Cerca prima una corrispondenza esatta e poi una semantica sopra soglia."""
        norm_q = normalize_query_text(query)
        exact_key = self._make_key(
            "ans", index_version, llm_provider, llm_model, top_k, norm_q
        )
        cutoff = time.time() - self.ttl_seconds
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT answer_text, chunks_json, created_at FROM answer_cache WHERE cache_key = ?",
                (exact_key,),
            ).fetchone()
            if row:
                if float(row[2]) >= cutoff:
                    chunks = [RetrievedChunk(**item) for item in json.loads(row[1])]
                    return row[0], chunks
                conn.execute("DELETE FROM answer_cache WHERE cache_key = ?", (exact_key,))

            if query_vector is None:
                return None

            candidates = conn.execute(
                """
                SELECT query_vector_json, answer_text, chunks_json
                FROM answer_cache
                WHERE index_version = ? AND llm_provider = ? AND llm_model = ?
                  AND top_k = ? AND created_at >= ?
                """,
                (index_version, llm_provider, llm_model, top_k, cutoff),
            ).fetchall()

        if not candidates:
            return None

        q_vec = query_vector.reshape(-1)
        best_sim = -1.0
        best_payload: tuple[str, str] | None = None
        for vec_json, ans_text, chunks_json in candidates:
            c_vec = np.asarray(json.loads(vec_json), dtype=np.float32)
            if c_vec.shape != q_vec.shape:
                continue
            sim = float(np.dot(q_vec, c_vec))
            if sim >= similarity_threshold and sim > best_sim:
                best_sim = sim
                best_payload = (ans_text, chunks_json)

        if best_payload is None:
            return None

        chunks = [RetrievedChunk(**item) for item in json.loads(best_payload[1])]
        return best_payload[0], chunks

    def set_answer(
        self,
        *,
        index_version: str,
        llm_provider: str,
        llm_model: str,
        top_k: int,
        query: str,
        query_vector: np.ndarray,
        answer_text: str,
        chunks: list[RetrievedChunk],
    ) -> None:
        norm_q = normalize_query_text(query)
        key = self._make_key(
            "ans", index_version, llm_provider, llm_model, top_k, norm_q
        )
        vec_list = query_vector.reshape(-1).tolist()
        chunks_payload = json.dumps([c.to_dict() for c in chunks], ensure_ascii=False)
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO answer_cache
                (cache_key, index_version, llm_provider, llm_model, top_k,
                 normalized_query, query_vector_json, answer_text, chunks_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    index_version,
                    llm_provider,
                    llm_model,
                    top_k,
                    norm_q,
                    json.dumps(vec_list),
                    answer_text,
                    chunks_payload,
                    now,
                ),
            )
            self._purge_expired_and_enforce_cap(conn, "answer_cache", now)
