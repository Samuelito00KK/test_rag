"""Pacchetto RAG IT: pipeline di retrieval ibrido e generazione sicura."""

from __future__ import annotations

from rag_it.config import Settings, load_settings
from rag_it.exceptions import (
    ConfigurationError,
    ExternalServiceError,
    IndexIntegrityError,
    IndexMismatchError,
    IndexNotFoundError,
    IngestionError,
    InputValidationError,
    PathSecurityError,
    PromptInjectionError,
    RagError,
    SecurityError,
)
from rag_it.ingest import ingest_documents
from rag_it.pipeline import AnswerResult, TokenUsage, answer_question
from rag_it.retriever import HybridRetriever, RetrievedChunk, retrieve

__all__ = [
    "AnswerResult",
    "ConfigurationError",
    "ExternalServiceError",
    "HybridRetriever",
    "IndexIntegrityError",
    "IndexMismatchError",
    "IndexNotFoundError",
    "IngestionError",
    "InputValidationError",
    "PathSecurityError",
    "PromptInjectionError",
    "RagError",
    "RetrievedChunk",
    "SecurityError",
    "Settings",
    "TokenUsage",
    "answer_question",
    "ingest_documents",
    "load_settings",
    "retrieve",
]

__version__ = "2.0.0"
