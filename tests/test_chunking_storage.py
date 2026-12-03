"""Test su chunking Markdown, storage JSON BM25 e fingerprint incrementale."""

from __future__ import annotations

from pathlib import Path

from rag_it.chunking import chunk_markdown_document, compact_section_label
from rag_it.config import Settings
from rag_it.ingest import ingest_documents
from rag_it.retriever import HybridRetriever, tokenize_for_bm25
from tests.conftest import DeterministicEmbeddingClient


def test_chunk_markdown_preserves_code_and_metadata() -> None:
    md = (
        "# Titolo Documento\n\n"
        "## Sezione Principale\n\n"
        "Paragrafo introduttivo con `TOKEN_TTL_SECONDS=900`.\n\n"
        "```bash\n"
        "kubectl rollout restart deployment/auth-worker -n auth\n"
        "```\n"
    )
    chunks = chunk_markdown_document(md, source_file="test.md", max_chars=800, overlap_chars=90)
    assert len(chunks) == 1
    assert chunks[0]["source_file"] == "test.md"
    assert chunks[0]["section"] == "Titolo Documento > Sezione Principale"
    assert "kubectl rollout restart deployment/auth-worker -n auth" in chunks[0]["text"]


def test_compact_section_label_drops_h1_prefix() -> None:
    assert (
        compact_section_label("Titolo > Sezione > Sottosezione")
        == "Sezione > Sottosezione"
    )
    assert compact_section_label("Titolo > Sezione") == "Sezione"
    assert compact_section_label("Titolo") == "Titolo"


def test_bm25_tokenizer_strips_stopwords_but_keeps_codes() -> None:
    tokens = tokenize_for_bm25("Come si risolve il codice AUTH_401_EXP in ambiente prod?")
    assert "il" not in tokens
    assert "come" not in tokens
    assert "auth_401_exp" in tokens
    assert "prod" in tokens


def test_fingerprint_skips_redundant_reingestion(
    tmp_path: Path, sample_docs_dir: Path, test_settings: Settings
) -> None:
    index_dir = tmp_path / "index"
    emb_client = DeterministicEmbeddingClient()

    first = ingest_documents(
        docs_dir=sample_docs_dir,
        index_dir=index_dir,
        settings=test_settings,
        embedding_client=emb_client,
    )
    assert first["skipped_reingest"] is False
    assert emb_client.calls == 1

    # Seconda esecuzione identica -> 0 chiamate embedding
    second = ingest_documents(
        docs_dir=sample_docs_dir,
        index_dir=index_dir,
        settings=test_settings,
        embedding_client=emb_client,
    )
    assert second["skipped_reingest"] is True
    assert emb_client.calls == 1

    # Con force=True riesegue
    third = ingest_documents(
        docs_dir=sample_docs_dir,
        index_dir=index_dir,
        force=True,
        settings=test_settings,
        embedding_client=emb_client,
    )
    assert third["skipped_reingest"] is False
    assert emb_client.calls == 2

    # L'indice caricato senza pickle funziona in retrieval
    retriever = HybridRetriever(
        index_dir=index_dir, settings=test_settings, embedding_client=emb_client
    )
    hits = retriever.retrieve("chronyc tracking AUTH_401_EXP", top_k=2)
    assert hits and hits[0].source_file == "auth.md"
