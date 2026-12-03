"""Persistenza sicura degli indici FAISS, BM25 (JSON, senza pickle) e metadati con checksum."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from rag_it.config import (
    BM25_CORPUS_FILE,
    CHUNKS_FILE,
    FAISS_INDEX_FILE,
    INDEX_META_FILE,
)
from rag_it.exceptions import (
    IndexIntegrityError,
    IndexMismatchError,
    IndexNotFoundError,
)
from rag_it.security import (
    ensure_safe_index_file,
    resolve_safe_directory,
    sha256_file,
    verify_index_checksums,
)

_LEGACY_PICKLE_FILE = "bm25.pkl"
_REQUIRED_CHUNK_KEYS = {"chunk_id", "source_file", "section", "chunk_index", "text"}


def compute_corpus_fingerprint(
    files: list[tuple[str, bytes]],
    *,
    embedding_provider: str,
    embedding_model: str,
    max_chars: int,
    overlap_chars: int,
) -> str:
    """Calcola un fingerprint deterministico SHA-256 su sorgenti e configurazione di chunking."""
    hasher = hashlib.sha256()
    header = (
        f"provider={embedding_provider}|model={embedding_model}|"
        f"max_chars={max_chars}|overlap_chars={overlap_chars}"
    )
    hasher.update(header.encode("utf-8"))
    for rel_name, payload in sorted(files, key=lambda item: item[0]):
        hasher.update(b"\x00")
        hasher.update(rel_name.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(hashlib.sha256(payload).digest())
    return hasher.hexdigest()


def save_index(
    index_dir: Path | str,
    *,
    faiss_index: Any,
    tokenized_corpus: list[list[str]],
    chunks: list[dict[str, Any]],
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Salva FAISS, corpus BM25 JSON, chunk e metadati con checksum SHA-256."""
    import faiss

    safe_dir = resolve_safe_directory(index_dir, must_exist=False)
    safe_dir.mkdir(parents=True, exist_ok=True)

    faiss_path = ensure_safe_index_file(safe_dir, FAISS_INDEX_FILE)
    bm25_path = ensure_safe_index_file(safe_dir, BM25_CORPUS_FILE)
    chunks_path = ensure_safe_index_file(safe_dir, CHUNKS_FILE)
    meta_path = ensure_safe_index_file(safe_dir, INDEX_META_FILE)

    # Rimuove eventuali artefatti pickle legacy per sicurezza
    legacy_pkl = safe_dir / _LEGACY_PICKLE_FILE
    if legacy_pkl.exists() or legacy_pkl.is_symlink():
        legacy_pkl.unlink()

    faiss.write_index(faiss_index, str(faiss_path))

    bm25_payload = {
        "schema_version": 1,
        "tokenized_corpus": tokenized_corpus,
    }
    with bm25_path.open("w", encoding="utf-8") as fh:
        json.dump(bm25_payload, fh, ensure_ascii=False)

    with chunks_path.open("w", encoding="utf-8") as fh:
        json.dump(chunks, fh, ensure_ascii=False, indent=2)

    checksums = {
        FAISS_INDEX_FILE: sha256_file(faiss_path),
        BM25_CORPUS_FILE: sha256_file(bm25_path),
        CHUNKS_FILE: sha256_file(chunks_path),
    }
    final_meta = {**meta, "checksums": checksums}
    with meta_path.open("w", encoding="utf-8") as fh:
        json.dump(final_meta, fh, ensure_ascii=False, indent=2)

    return final_meta


def load_index_meta(index_dir: Path | str) -> dict[str, Any] | None:
    """Legge in modo sicuro `index_meta.json` se presente, altrimenti restituisce `None`."""
    safe_dir = resolve_safe_directory(index_dir, must_exist=False)
    meta_path = ensure_safe_index_file(safe_dir, INDEX_META_FILE)
    if not meta_path.exists():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IndexIntegrityError(
            "File index_meta.json illeggibile o corrotto. Riesegui l'indicizzazione."
        ) from exc
    if not isinstance(data, dict):
        raise IndexIntegrityError("Formato index_meta.json non valido.")
    return data


def load_index(
    index_dir: Path | str,
    *,
    expected_provider: str,
    expected_model: str,
) -> tuple[dict[str, Any], list[dict[str, Any]], Any, Any]:
    """Carica e verifica integrità/schema di tutti gli artefatti locali senza pickle."""
    safe_dir = resolve_safe_directory(index_dir, must_exist=False)
    required_names = (
        FAISS_INDEX_FILE,
        BM25_CORPUS_FILE,
        CHUNKS_FILE,
        INDEX_META_FILE,
    )
    missing: list[str] = []
    paths: dict[str, Path] = {}
    for name in required_names:
        file_path = ensure_safe_index_file(safe_dir, name)
        paths[name] = file_path
        if not file_path.exists():
            missing.append(name)

    if not safe_dir.exists() or missing:
        missing_desc = ", ".join(missing) if missing else safe_dir.name
        raise IndexNotFoundError(
            f"Indice locale non trovato o incompleto (mancante: {missing_desc}). "
            "Esegui prima `python -m rag_it ingest`."
        )

    meta = load_index_meta(safe_dir)
    assert meta is not None

    indexed_provider = meta.get("embedding_provider")
    indexed_model = meta.get("embedding_model")
    if indexed_provider != expected_provider or indexed_model != expected_model:
        raise IndexMismatchError(
            "Disallineamento tra l'indice su disco e la configurazione attiva:\n"
            f"  - Indice su disco: {indexed_provider}/{indexed_model}\n"
            f"  - Configurazione corrente: {expected_provider}/{expected_model}\n"
            "Riesegui `python -m rag_it ingest --force` per rigenerare l'indice."
        )

    verify_index_checksums(safe_dir, meta)

    try:
        chunks = json.loads(paths[CHUNKS_FILE].read_text(encoding="utf-8"))
        bm25_payload = json.loads(paths[BM25_CORPUS_FILE].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IndexIntegrityError(
            "Errore nel parsing JSON degli artefatti dell'indice. Riesegui l'indicizzazione."
        ) from exc

    if not isinstance(chunks, list) or not chunks:
        raise IndexNotFoundError(
            "Il file chunks.json non contiene chunk validi. Riesegui l'indicizzazione."
        )
    for item in chunks:
        if not isinstance(item, dict) or not _REQUIRED_CHUNK_KEYS.issubset(item.keys()):
            raise IndexIntegrityError("Schema chunk non valido in chunks.json.")

    if (
        not isinstance(bm25_payload, dict)
        or bm25_payload.get("schema_version") != 1
        or not isinstance(bm25_payload.get("tokenized_corpus"), list)
    ):
        raise IndexIntegrityError("Schema non valido in bm25_corpus.json.")

    tokenized_corpus = bm25_payload["tokenized_corpus"]
    if len(tokenized_corpus) != len(chunks):
        raise IndexIntegrityError(
            "Numero di documenti BM25 non coerente con il numero di chunk."
        )

    import faiss
    from rank_bm25 import BM25Okapi

    faiss_index = faiss.read_index(str(paths[FAISS_INDEX_FILE]))
    if int(faiss_index.ntotal) != len(chunks):
        raise IndexIntegrityError(
            "Numero di vettori FAISS non coerente con il numero di chunk."
        )

    bm25_index = BM25Okapi(tokenized_corpus)
    return meta, chunks, faiss_index, bm25_index
