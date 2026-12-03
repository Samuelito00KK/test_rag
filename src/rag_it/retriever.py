"""Motore di retrieval ibrido (FAISS + BM25 + RRF), stopword italiane e filtro rilevanza."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np

from rag_it.cache import LocalCache, RetrievedChunk
from rag_it.clients import EmbeddingClient
from rag_it.config import (
    CACHE_DB_FILE,
    DEFAULT_INDEX_DIR,
    Settings,
    load_settings,
)
from rag_it.logging_utils import get_logger
from rag_it.security import sanitize_and_validate_query
from rag_it.storage import load_index

logger = get_logger("rag_it.retriever")

_TOKEN_PATTERN = re.compile(
    r"[a-z0-9àèéìòùáéíóú]+(?:[._/-][a-z0-9àèéìòùáéíóú]+)*"
)
# Identificatori tecnici distintivi (es. AUTH_401_EXP, TOKEN_TTL_SECONDS, auth-worker, v2.4)
_TECH_ID_PATTERN = re.compile(
    r"\b(?:[A-Z][A-Z0-9_]{2,}|[a-z]+(?:-[a-z0-9]+)+|v\d+\.\d+|[a-z]+\d+_[a-z0-9_]+)\b"
)
# Codici errore strutturati (es. AUTH_401_EXP, SVL_999_NULL, PG_POOL_09)
_ERROR_CODE_PATTERN = re.compile(r"\b[A-Z]{2,}[A-Z0-9]*_(?:[0-9]{2,3}|[A-Z0-9]+)(?:_[A-Z0-9]+)+\b")

ITALIAN_STOPWORDS: frozenset[str] = frozenset(
    {
        "il", "lo", "la", "i", "gli", "le", "un", "uno", "una",
        "di", "a", "da", "in", "con", "su", "per", "tra", "fra",
        "del", "dello", "della", "dei", "degli", "delle",
        "al", "allo", "alla", "ai", "agli", "alle",
        "dal", "dallo", "dalla", "dai", "dagli", "dalle",
        "nel", "nello", "nella", "nei", "negli", "nelle",
        "sul", "sullo", "sulla", "sui", "sugli", "sulle",
        "che", "chi", "cui", "come", "cosa", "quale", "quali",
        "quando", "dove", "quanto", "quanti", "quanta", "quante",
        "perché", "perche", "se", "non", "più", "piu", "anche",
        "sono", "è", "ed", "od", "ma", "oppure", "può", "puo",
        "essere", "fare", "va", "vanno", "deve", "devono", "serve", "servono",
        "bisogna", "caso", "eseguire", "seguire", "usare", "usato", "usati",
        "configurato", "configurati", "prevista", "previsto", "direttamente",
        "significa", "indica", "risolve", "risolvere", "verifiche", "regole",
        "rispettare", "modificare", "procedura", "valore", "range", "consentito",
        "aggiornata", "versione", "sistema", "ambiente", "servizio", "errore",
        "codice", "sigla", "prerequisiti", "variabile", "variabili", "limiti",
    }
)


def tokenize_for_bm25(text: str) -> list[str]:
    """Tokenizza testo tecnico rimuovendo stopword italiane e preservando codici/sub-token."""
    tokens: list[str] = []
    for match in _TOKEN_PATTERN.finditer(text.lower()):
        token = match.group(0)
        if len(token) < 2 or token in ITALIAN_STOPWORDS:
            continue
        tokens.append(token)
        if any(sep in token for sep in ("_", "-", ".", "/")):
            for part in re.split(r"[._/-]+", token):
                if len(part) >= 2 and part != token and part not in ITALIAN_STOPWORDS:
                    tokens.append(part)
    return tokens


def format_searchable_chunk(chunk: dict[str, Any]) -> str:
    """Compone il testo usato per embedding e BM25 includendo file e sezione."""
    return f"File: {chunk['source_file']}\nSezione: {chunk['section']}\n\n{chunk['text']}"


class HybridRetriever:
    """Motore di ricerca ibrido FAISS + BM25 con RRF, boost identificatori e diversificazione."""

    def __init__(
        self,
        index_dir: Path | str = DEFAULT_INDEX_DIR,
        settings: Settings | None = None,
        rrf_k: int = 60,
        embedding_client: EmbeddingClient | None = None,
    ) -> None:
        self.index_dir = Path(index_dir)
        self.rrf_k = rrf_k
        self.settings = settings or load_settings(require_embedding=True, require_llm=False)
        self.embedding_client = embedding_client or EmbeddingClient(self.settings)
        self.cache = (
            LocalCache(
                self.index_dir / CACHE_DB_FILE,
                ttl_seconds=self.settings.cache_ttl_seconds,
                max_entries=self.settings.cache_max_entries,
            )
            if self.settings.enable_cache
            else None
        )

        self.meta: dict[str, Any] = {}
        self.chunks: list[dict[str, Any]] = []
        self.faiss_index: Any = None
        self.bm25_index: Any = None
        self._corpus_lower_blobs: list[str] = []
        self._load_indices()

    def _load_indices(self) -> None:
        meta, chunks, faiss_index, bm25_index = load_index(
            self.index_dir,
            expected_provider=self.settings.embedding_provider,
            expected_model=self.settings.embedding_model,
        )
        self.meta = meta
        self.chunks = chunks
        self.faiss_index = faiss_index
        self.bm25_index = bm25_index
        self._corpus_lower_blobs = [
            f"{c['section']}\n{c['text']}".lower() for c in chunks
        ]

    def get_query_vector(self, query: str, *, use_cache: bool = True) -> np.ndarray:
        """Restituisce il vettore normalizzato della query sfruttando la cache locale."""
        if use_cache and self.cache is not None:
            cached = self.cache.get_query_embedding(
                self.settings.embedding_provider,
                self.settings.embedding_model,
                query,
            )
            if cached is not None:
                return cached

        vec = self.embedding_client.embed_query(query)
        if self.cache is not None:
            self.cache.set_query_embedding(
                self.settings.embedding_provider,
                self.settings.embedding_model,
                query,
                vec,
            )
        return vec

    def _has_unknown_error_code(self, query: str) -> bool:
        """Rileva codici errore formattati esplicitamente assenti dall'intero corpus."""
        codes = {m.group(0) for m in _ERROR_CODE_PATTERN.finditer(query)}
        if not codes:
            return False
        for code in codes:
            code_lower = code.lower()
            if not any(code_lower in blob for blob in self._corpus_lower_blobs):
                logger.info(
                    "Unknown error code not present in corpus; short-circuiting",
                    extra={"event": "retriever.unknown_error_code", "code": code},
                )
                return True
        return False

    def retrieve(
        self,
        query: str,
        top_k: int | None = None,
        candidate_multiplier: int = 4,
        query_vector: np.ndarray | None = None,
        use_cache: bool = True,
    ) -> list[RetrievedChunk]:
        """Recupera i `top_k` chunk migliori con RRF, boost codici e filtro di rilevanza."""
        cleaned_query = sanitize_and_validate_query(
            query, max_chars=self.settings.max_query_chars
        )
        limit = top_k if top_k is not None else self.settings.top_k
        if limit < 1:
            raise ValueError("top_k deve essere >= 1.")

        if self._has_unknown_error_code(cleaned_query):
            return []

        num_chunks = len(self.chunks)
        candidate_k = min(num_chunks, max(limit * candidate_multiplier, 20))

        # 1. Ricerca vettoriale FAISS (similarità coseno su vettori L2-normalizzati)
        q_vec = (
            query_vector
            if query_vector is not None
            else self.get_query_vector(cleaned_query, use_cache=use_cache)
        )
        distances, indices = self.faiss_index.search(q_vec, candidate_k)

        vector_ranks: dict[int, int] = {}
        vector_scores: dict[int, float] = {}
        rank_counter = 1
        for idx, score in zip(indices[0], distances[0]):
            if idx < 0 or idx >= num_chunks:
                continue
            vector_ranks[int(idx)] = rank_counter
            vector_scores[int(idx)] = float(score)
            rank_counter += 1

        # 2. Ricerca lessicale BM25 (stopword rimosse)
        query_tokens = tokenize_for_bm25(cleaned_query)
        bm25_ranks: dict[int, int] = {}
        bm25_scores: dict[int, float] = {}
        if query_tokens:
            raw_scores = self.bm25_index.get_scores(query_tokens)
            positive_hits = [
                (idx, float(score))
                for idx, score in enumerate(raw_scores)
                if float(score) > 0.0
            ]
            positive_hits.sort(key=lambda item: item[1], reverse=True)
            for rank, (idx, score) in enumerate(positive_hits[:candidate_k], start=1):
                bm25_ranks[idx] = rank
                bm25_scores[idx] = score

        tech_identifiers = {
            m.group(0).lower() for m in _TECH_ID_PATTERN.finditer(cleaned_query)
        }

        # 3. Fusione RRF + micro-boost per match esatto su identificatori tecnici
        candidate_indices = set(vector_ranks.keys()) | set(bm25_ranks.keys())
        fused: list[tuple[float, float, float, int]] = []
        for idx in candidate_indices:
            rrf_score = 0.0
            if idx in vector_ranks:
                rrf_score += 1.0 / (self.rrf_k + vector_ranks[idx])
            if idx in bm25_ranks:
                rrf_score += 1.0 / (self.rrf_k + bm25_ranks[idx])

            if tech_identifiers:
                haystack = self._corpus_lower_blobs[idx]
                id_hits = sum(1 for ident in tech_identifiers if ident in haystack)
                rrf_score += 0.003 * id_hits

            fused.append(
                (
                    rrf_score,
                    vector_scores.get(idx, -1.0),
                    bm25_scores.get(idx, 0.0),
                    idx,
                )
            )

        fused.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)

        # 4. Filtro di rilevanza calibrato + diversificazione per file
        min_vec = self.settings.min_vector_score
        min_bm25 = self.settings.min_bm25_score
        bm25_vec_floor = max(0.0, min_vec - 0.12)
        max_per_file = self.settings.max_chunks_per_file

        selected_indices: list[tuple[float, int]] = []
        overflow_indices: list[tuple[float, int]] = []
        file_counts: dict[str, int] = {}

        for rrf_score, vec_score, bm25_score, idx in fused:
            passes_vector = vec_score >= min_vec
            passes_hybrid = bm25_score >= min_bm25 and vec_score >= bm25_vec_floor
            if not (passes_vector or passes_hybrid):
                continue

            fname = self.chunks[idx]["source_file"]
            if file_counts.get(fname, 0) < max_per_file:
                selected_indices.append((rrf_score, idx))
                file_counts[fname] = file_counts.get(fname, 0) + 1
            else:
                overflow_indices.append((rrf_score, idx))

        final_pairs = selected_indices[:limit]
        if len(final_pairs) < limit:
            needed = limit - len(final_pairs)
            final_pairs.extend(overflow_indices[:needed])

        results: list[RetrievedChunk] = []
        for rrf_score, idx in final_pairs:
            chunk = self.chunks[idx]
            results.append(
                RetrievedChunk(
                    chunk_id=chunk["chunk_id"],
                    source_file=chunk["source_file"],
                    section=chunk["section"],
                    chunk_index=chunk["chunk_index"],
                    text=chunk["text"],
                    rrf_score=round(rrf_score, 6),
                    vector_score=(
                        round(vector_scores[idx], 4) if idx in vector_scores else None
                    ),
                    vector_rank=vector_ranks.get(idx),
                    bm25_score=(
                        round(bm25_scores[idx], 4) if idx in bm25_scores else None
                    ),
                    bm25_rank=bm25_ranks.get(idx),
                )
            )

        return results


def retrieve(
    query: str,
    top_k: int = 3,
    index_dir: Path | str = DEFAULT_INDEX_DIR,
) -> list[RetrievedChunk]:
    """Funzione di utilità per eseguire una ricerca ibrida one-shot."""
    retriever = HybridRetriever(index_dir=index_dir)
    return retriever.retrieve(query=query, top_k=top_k)
