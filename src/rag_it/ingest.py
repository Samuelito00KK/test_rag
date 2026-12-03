"""Pipeline di ingestione incrementale (fingerprint SHA-256) e indicizzazione sicura."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rag_it.chunking import chunk_markdown_document
from rag_it.clients import EmbeddingClient
from rag_it.config import (
    DEFAULT_INDEX_DIR,
    DEFAULT_MANUALS_DIR,
    Settings,
    load_settings,
)
from rag_it.exceptions import IndexIntegrityError, IngestionError
from rag_it.logging_utils import get_logger
from rag_it.retriever import format_searchable_chunk, tokenize_for_bm25
from rag_it.security import iter_safe_markdown_files, verify_index_checksums
from rag_it.storage import compute_corpus_fingerprint, load_index_meta, save_index

logger = get_logger("rag_it.ingest")


def ingest_documents(
    docs_dir: Path | str = DEFAULT_MANUALS_DIR,
    index_dir: Path | str = DEFAULT_INDEX_DIR,
    *,
    max_chars: int | None = None,
    overlap_chars: int | None = None,
    force: bool = False,
    settings: Settings | None = None,
    embedding_client: EmbeddingClient | None = None,
) -> dict[str, Any]:
    """Indicizza i file `.md` in `docs_dir`, saltando il re-embedding se il corpus è invariato."""
    started = time.perf_counter()
    active_settings = settings or load_settings(require_embedding=True, require_llm=False)

    effective_max_chars = (
        max_chars if max_chars is not None else active_settings.chunk_max_chars
    )
    effective_overlap = (
        overlap_chars
        if overlap_chars is not None
        else active_settings.chunk_overlap_chars
    )

    if effective_max_chars < 200:
        raise IngestionError("max_chars deve essere >= 200.")
    if effective_overlap < 0 or effective_overlap >= effective_max_chars:
        raise IngestionError(
            "overlap_chars deve essere compreso tra 0 e max_chars - 1."
        )

    resolved_docs = Path(docs_dir)
    if not resolved_docs.exists() or not resolved_docs.is_dir():
        raise IngestionError(
            f"Cartella manuali '{resolved_docs.name}' non trovata. "
            "Assicurati che esista e contenga file `.md`."
        )

    md_files = iter_safe_markdown_files(
        resolved_docs, max_file_bytes=active_settings.max_doc_bytes
    )
    if not md_files:
        raise IngestionError(
            f"Nessun file `.md` trovato nella cartella '{resolved_docs.name}'."
        )

    base_docs = resolved_docs.resolve()
    raw_files: list[tuple[str, bytes, str]] = []
    for md_path in md_files:
        raw_bytes = md_path.read_bytes()
        try:
            text_content = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise IngestionError(
                f"Il file '{md_path.name}' non è codificato in UTF-8 valido."
            ) from exc
        if not text_content.strip():
            continue
        rel_name = md_path.relative_to(base_docs).as_posix()
        raw_files.append((rel_name, raw_bytes, text_content))

    if not raw_files:
        raise IngestionError("I file Markdown trovati sono vuoti o privi di testo.")

    fingerprint = compute_corpus_fingerprint(
        [(rel, b) for rel, b, _ in raw_files],
        embedding_provider=active_settings.embedding_provider,
        embedding_model=active_settings.embedding_model,
        max_chars=effective_max_chars,
        overlap_chars=effective_overlap,
    )

    resolved_index = Path(index_dir)
    if not force:
        existing_meta = load_index_meta(resolved_index)
        if existing_meta and existing_meta.get("corpus_fingerprint") == fingerprint:
            try:
                verify_index_checksums(resolved_index, existing_meta)
                logger.info(
                    "Corpus unchanged and checksums verified; skipping re-ingestion",
                    extra={
                        "event": "ingest.skipped",
                        "corpus_fingerprint": fingerprint[:12],
                        "num_chunks": existing_meta.get("num_chunks"),
                    },
                )
                return {**existing_meta, "skipped_reingest": True}
            except IndexIntegrityError:
                logger.warning(
                    "Existing index failed integrity check; rebuilding index",
                    extra={"event": "ingest.rebuild_on_integrity_error"},
                )

    all_chunks: list[dict[str, Any]] = []
    chunks_per_file: dict[str, int] = {}
    for rel_name, _, content in raw_files:
        doc_chunks = chunk_markdown_document(
            content=content,
            source_file=rel_name,
            max_chars=effective_max_chars,
            overlap_chars=effective_overlap,
        )
        all_chunks.extend(doc_chunks)
        chunks_per_file[rel_name] = len(doc_chunks)

    if not all_chunks:
        raise IngestionError("Nessun chunk indicizzabile estratto dai documenti.")

    searchable_texts = [format_searchable_chunk(chunk) for chunk in all_chunks]
    client = embedding_client or EmbeddingClient(active_settings)
    embeddings = client.embed_texts(searchable_texts)

    import faiss

    embedding_dim = int(embeddings.shape[1])
    faiss_index = faiss.IndexFlatIP(embedding_dim)
    faiss_index.add(embeddings)

    tokenized_corpus = [tokenize_for_bm25(text) for text in searchable_texts]

    meta = {
        "embedding_provider": active_settings.embedding_provider,
        "embedding_model": active_settings.embedding_model,
        "embedding_dim": embedding_dim,
        "num_chunks": len(all_chunks),
        "chunks_per_file": chunks_per_file,
        "source_files": list(chunks_per_file.keys()),
        "max_chars": effective_max_chars,
        "overlap_chars": effective_overlap,
        "corpus_fingerprint": fingerprint,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
    }

    saved_meta = save_index(
        resolved_index,
        faiss_index=faiss_index,
        tokenized_corpus=tokenized_corpus,
        chunks=all_chunks,
        meta=meta,
    )
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
    logger.info(
        "Ingestion completed",
        extra={
            "event": "ingest.completed",
            "num_files": len(chunks_per_file),
            "num_chunks": len(all_chunks),
            "elapsed_ms": elapsed_ms,
        },
    )
    return {**saved_meta, "skipped_reingest": False}
