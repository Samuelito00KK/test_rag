"""Smoke test end-to-end della pipeline, cache semantica, short-circuit e retry."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from rag_it.clients import EmbeddingClient, LLMClient
from rag_it.config import Settings
from rag_it.pipeline import OUT_OF_SCOPE_MESSAGE, answer_question
from rag_it.retriever import HybridRetriever
from tests.conftest import DeterministicEmbeddingClient, FakeLLMClient


def test_smoke_pipeline_cache_and_short_circuit(
    built_test_index: tuple[Path, DeterministicEmbeddingClient],
    test_settings: Settings,
) -> None:
    index_dir, emb_client = built_test_index
    retriever = HybridRetriever(
        index_dir=index_dir, settings=test_settings, embedding_client=emb_client
    )
    fake_llm = FakeLLMClient(fixed_answer="Usare chronyc tracking per verificare NTP.")

    # 1. Prima query in-scope -> chiama LLM e salva in cache
    res1 = answer_question(
        "Come verifico AUTH_401_EXP?",
        retriever=retriever,
        settings=test_settings,
        llm_client=fake_llm,
    )
    assert res1.cached is False
    assert res1.short_circuited is False
    assert res1.usage.total_tokens == 150
    assert fake_llm.calls == 1
    assert "<untrusted_context>" in fake_llm.last_user_prompt

    # 2. Seconda query identica -> hit cache, 0 chiamate LLM
    res2 = answer_question(
        "Come verifico AUTH_401_EXP?",
        retriever=retriever,
        settings=test_settings,
        llm_client=fake_llm,
    )
    assert res2.cached is True
    assert res2.usage.total_tokens == 0
    assert fake_llm.calls == 1

    # 3. Codice errore inesistente -> short-circuit a 0 token LLM
    res3 = answer_question(
        "Come si risolve SVL_999_NULL?",
        retriever=retriever,
        settings=test_settings,
        llm_client=fake_llm,
    )
    assert res3.short_circuited is True
    assert res3.answer == OUT_OF_SCOPE_MESSAGE
    assert res3.usage.total_tokens == 0
    assert fake_llm.calls == 1


def test_clients_retry_on_transient_errors(
    test_settings: Settings, monkeypatch
) -> None:
    monkeypatch.setattr("rag_it.clients.time.sleep", lambda _s: None)

    # Mock OpenAI LLMClient con due errori transitori 429 seguiti da successo
    openai_settings = Settings(
        embedding_provider="openai",
        llm_provider="openai",
        embedding_model="text-embedding-3-small",
        llm_model="gpt-4o-mini",
        embedding_api_key="sk-test-1234567890abcdef",
        llm_api_key="sk-test-1234567890abcdef",
        max_retries=4,
    )
    llm_client = LLMClient(openai_settings)

    mock_response = MagicMock()
    mock_response.choices = [MagicMock(message=MagicMock(content="OK dopo retry"))]
    mock_response.usage = MagicMock(prompt_tokens=10, completion_tokens=5, total_tokens=15)

    attempts = {"count": 0}

    def flaky_create(**_kwargs):
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise RuntimeError("429 RESOURCE_EXHAUSTED")
        return mock_response

    mock_sdk = MagicMock()
    mock_sdk.chat.completions.create.side_effect = flaky_create
    llm_client._client = mock_sdk

    text, usage = llm_client.generate("sys", "usr")
    assert text == "OK dopo retry"
    assert usage.total_tokens == 15
    assert attempts["count"] == 3

    # Verifica anche EmbeddingClient retry
    emb_client = EmbeddingClient(openai_settings)
    emb_attempts = {"count": 0}
    emb_resp = MagicMock()
    emb_resp.data = [MagicMock(index=0, embedding=[1.0, 0.0, 0.0])]

    def flaky_emb(**_kwargs):
        emb_attempts["count"] += 1
        if emb_attempts["count"] == 1:
            raise RuntimeError("503 UNAVAILABLE")
        return emb_resp

    mock_emb_sdk = MagicMock()
    mock_emb_sdk.embeddings.create.side_effect = flaky_emb
    emb_client._client = mock_emb_sdk

    vecs = emb_client.embed_query("test")
    assert vecs.shape == (1, 3)
    assert emb_attempts["count"] == 2
