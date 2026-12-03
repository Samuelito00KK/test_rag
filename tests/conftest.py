"""Fixture condivise e mock deterministici offline per i test pytest."""

from __future__ import annotations

import hashlib
import os

os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

import faiss  # noqa: F401
import re
from pathlib import Path

import numpy as np
import pytest

from rag_it.clients import TokenUsage, normalize_vectors
from rag_it.config import Settings
from rag_it.ingest import ingest_documents

_WORD_RE = re.compile(r"[a-z0-9_.-]+")


class DeterministicEmbeddingClient:
    """Embedding client offline basato su hashing deterministico n-grammi/token."""

    def __init__(self, dim: int = 128) -> None:
        self.dim = dim
        self.calls: int = 0

    def _encode_one(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        for token in _WORD_RE.findall(text.lower()):
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign
            # Boost token tecnici composti
            if "_" in token or "-" in token:
                vec[(idx + 17) % self.dim] += sign * 1.5
        if float(np.linalg.norm(vec)) == 0.0:
            vec[0] = 1.0
        return vec

    def embed_texts(
        self, texts: list[str], batch_size: int = 32, max_retries: int | None = None
    ) -> np.ndarray:
        self.calls += 1
        matrix = np.stack([self._encode_one(t) for t in texts], axis=0)
        return normalize_vectors(matrix)

    def embed_query(self, query: str) -> np.ndarray:
        return self.embed_texts([query], batch_size=1)


class FakeLLMClient:
    """Client LLM fittizio per verificare isolamenti prompt, cache e short-circuit."""

    def __init__(self, fixed_answer: str = "Risposta tecnica simulata.") -> None:
        self.fixed_answer = fixed_answer
        self.calls: int = 0
        self.last_system_prompt: str = ""
        self.last_user_prompt: str = ""

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        max_retries: int | None = None,
    ) -> tuple[str, TokenUsage]:
        self.calls += 1
        self.last_system_prompt = system_prompt
        self.last_user_prompt = user_prompt
        return self.fixed_answer, TokenUsage(input_tokens=120, output_tokens=30, total_tokens=150)


@pytest.fixture()
def test_settings() -> Settings:
    """Impostazioni isolate di test senza chiavi reali."""
    return Settings(
        embedding_provider="gemini",
        llm_provider="gemini",
        embedding_model="gemini-embedding-001",
        llm_model="gemini-3.5-flash-lite",
        embedding_api_key="AIzaFakeTestKeyForUnitTestsOnly0000000000",
        llm_api_key="AIzaFakeTestKeyForUnitTestsOnly0000000000",
        min_vector_score=0.25,
        min_bm25_score=1.5,
        enable_cache=True,
        cache_similarity_threshold=0.96,
    )


@pytest.fixture()
def sample_docs_dir(tmp_path: Path) -> Path:
    """Crea una cartella di documenti di test in `tmp_path`."""
    docs = tmp_path / "manuals"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "auth.md").write_text(
        "# Servizio Auth\n\n"
        "## `AUTH_401_EXP`\n\n"
        "Errore dovuto a deriva NTP superiore a 5 minuti. Verificare con `chronyc tracking`.\n",
        encoding="utf-8",
    )
    (docs / "deploy.md").write_text(
        "# Manuale Deploy\n\n"
        "## Procedura v2.4\n\n"
        "Usare `kubectl rollout restart deployment/auth-worker -n auth` e `TOKEN_TTL_SECONDS=900`.\n",
        encoding="utf-8",
    )
    return docs


@pytest.fixture()
def built_test_index(
    tmp_path: Path, sample_docs_dir: Path, test_settings: Settings
) -> tuple[Path, DeterministicEmbeddingClient]:
    """Esegue un'ingestione offline completa su indice temporaneo."""
    index_dir = tmp_path / "index"
    emb_client = DeterministicEmbeddingClient()
    ingest_documents(
        docs_dir=sample_docs_dir,
        index_dir=index_dir,
        settings=test_settings,
        embedding_client=emb_client,
    )
    return index_dir, emb_client
