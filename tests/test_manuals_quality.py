"""Test di integrità e qualità retrieval sui 10 manuali (inclusi i 5 nuovi)."""

from __future__ import annotations

from pathlib import Path

import pytest

from rag_it.config import DEFAULT_MANUALS_DIR, Settings
from rag_it.ingest import ingest_documents
from rag_it.retriever import HybridRetriever
from tests.conftest import DeterministicEmbeddingClient

ALL_EXPECTED_MANUALS = (
    "codici-errore.md",
    "manuale-deploy.md",
    "release-notes-v2.4.md",
    "troubleshooting-rete.md",
    "wiki-architettura.md",
    "manuale-utente-portale-iam.md",
    "manuale-utente-cli-authctl.md",
    "manuale-tecnico-postgresql-ha.md",
    "manuale-tecnico-sicurezza-tls-jwt.md",
    "runbook-disaster-recovery.md",
)

NEW_MANUALS = ALL_EXPECTED_MANUALS[5:]


def test_all_ten_manuals_exist_and_have_structured_sections() -> None:
    assert DEFAULT_MANUALS_DIR.is_dir()
    present = {p.name for p in DEFAULT_MANUALS_DIR.glob("*.md")}
    for fname in ALL_EXPECTED_MANUALS:
        assert fname in present, f"Manuale mancante: {fname}"
        content = (DEFAULT_MANUALS_DIR / fname).read_text(encoding="utf-8")
        assert len(content.strip()) > 500

    for fname in NEW_MANUALS:
        content = (DEFAULT_MANUALS_DIR / fname).read_text(encoding="utf-8")
        assert "## Specifiche tecniche" in content
        assert "## Procedure operative" in content
        assert "## Troubleshooting" in content
        assert "## Avvertenze di sicurezza" in content


@pytest.mark.parametrize(
    ("query", "expected_file"),
    [
        (
            "Scadenza API_KEY_MAX_DAYS e codice IAM_429_LOCK sul portale IAM",
            "manuale-utente-portale-iam.md",
        ),
        (
            "Versione minima authctl permessi config.yaml 0600 --change-ticket",
            "manuale-utente-cli-authctl.md",
        ),
        (
            "PgBouncer PGBOUNCER_DEFAULT_POOL_SIZE Patroni switchover PG_REPL_LAG",
            "manuale-tecnico-postgresql-ha.md",
        ),
        (
            "Rotazione chiavi JWKS_GRACE_HOURS mTLS cert-manager SPIFFE SEC_495_MTLS",
            "manuale-tecnico-sicurezza-tls-jwt.md",
        ),
        (
            "Disaster recovery RPO RTO eu-west-1 k8s-prod-dr-eu DR_SYNC_FAIL",
            "runbook-disaster-recovery.md",
        ),
    ],
)
def test_retrieval_finds_each_new_manual(
    tmp_path: Path,
    test_settings: Settings,
    query: str,
    expected_file: str,
) -> None:
    index_dir = tmp_path / "full_index"
    emb_client = DeterministicEmbeddingClient(dim=256)
    meta = ingest_documents(
        docs_dir=DEFAULT_MANUALS_DIR,
        index_dir=index_dir,
        settings=test_settings,
        embedding_client=emb_client,
    )
    assert meta["num_chunks"] >= 30
    assert set(meta["source_files"]) == set(ALL_EXPECTED_MANUALS)

    retriever = HybridRetriever(
        index_dir=index_dir, settings=test_settings, embedding_client=emb_client
    )
    hits = retriever.retrieve(query, top_k=3)
    assert any(h.source_file == expected_file for h in hits), (
        f"Atteso '{expected_file}' nei top-3 per '{query}', trovati: {[h.source_file for h in hits]}"
    )
