"""Configurazione centralizzata, validazione variabili d'ambiente e costanti di progetto."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

from rag_it.exceptions import ConfigurationError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANUALS_DIR = PROJECT_ROOT / "data" / "manuals"
DEFAULT_INDEX_DIR = PROJECT_ROOT / "index"
DEFAULT_REPORTS_DIR = PROJECT_ROOT / "reports"

FAISS_INDEX_FILE = "faiss.index"
BM25_CORPUS_FILE = "bm25_corpus.json"
CHUNKS_FILE = "chunks.json"
INDEX_META_FILE = "index_meta.json"
CACHE_DB_FILE = "rag_cache.db"

SUPPORTED_PROVIDERS = ("openai", "gemini")

DEFAULT_MODELS = {
    "openai": {
        "embedding": "text-embedding-3-small",
        "llm": "gpt-4o-mini",
    },
    "gemini": {
        "embedding": "gemini-embedding-001",
        "llm": "gemini-3.5-flash-lite",
    },
}

_PLACEHOLDER_PREFIXES = (
    "inserisci_",
    "your-",
    "your_",
    "replace_",
    "changeme",
    "<",
)
_PLACEHOLDER_EXACT = {
    "sk-...",
    "...",
    "api_key",
    "your_api_key",
    "your_gemini_api_key_here",
    "your_openai_api_key_here",
}


@dataclass(frozen=True)
class Settings:
    """Configurazione runtime caricata da `.env` e variabili d'ambiente."""

    embedding_provider: str
    llm_provider: str
    embedding_model: str
    llm_model: str
    embedding_api_key: str = field(repr=False)
    llm_api_key: str = field(repr=False)
    openai_base_url: str | None = None
    top_k: int = 3
    temperature: float = 0.0
    max_output_tokens: int = 330
    max_context_chars: int = 2600
    min_vector_score: float = 0.635
    min_bm25_score: float = 3.5
    max_chunks_per_file: int = 2
    chunk_max_chars: int = 950
    chunk_overlap_chars: int = 90
    enable_cache: bool = True
    cache_similarity_threshold: float = 0.96
    cache_ttl_seconds: int = 604800
    cache_max_entries: int = 1000
    http_timeout_seconds: float = 30.0
    max_retries: int = 4
    max_query_chars: int = 1000
    max_doc_bytes: int = 2_097_152
    log_level: str = "INFO"
    log_format: str = "json"


def _is_missing_or_placeholder(value: str | None) -> bool:
    if value is None:
        return True
    cleaned = value.strip()
    if not cleaned:
        return True
    lowered = cleaned.lower()
    if lowered in _PLACEHOLDER_EXACT:
        return True
    return any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


def _validate_openai_base_url(raw_url: str | None) -> str | None:
    """Consente solo endpoint HTTPS (o localhost per test locali) prevenendo SSRF."""
    if raw_url is None:
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host:
        return cleaned
    if parsed.scheme == "http" and host in {"localhost", "127.0.0.1", "::1"}:
        return cleaned
    raise ConfigurationError(
        "OPENAI_BASE_URL non valido: è consentito solo HTTPS (o HTTP su localhost)."
    )


def _resolve_provider_api_key(provider: str, env_path: Path) -> str:
    if provider == "openai":
        key = os.getenv("OPENAI_API_KEY")
        var_names = "OPENAI_API_KEY"
    elif provider == "gemini":
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        var_names = "GEMINI_API_KEY (o GOOGLE_API_KEY)"
    else:
        raise ConfigurationError(
            f"Provider '{provider}' non supportato. Usa uno tra: {', '.join(SUPPORTED_PROVIDERS)}."
        )

    if _is_missing_or_placeholder(key):
        if not env_path.exists():
            raise ConfigurationError(
                f"Chiave API mancante ({var_names}) e file '.env' non trovato. "
                "Copia '.env.example' in '.env' e imposta la chiave API."
            )
        raise ConfigurationError(
            f"Chiave API mancante o ancora impostata su placeholder per {var_names}."
        )
    return key.strip()


def _resolve_model(provider: str, role: str) -> str:
    generic_var = "EMBEDDING_MODEL" if role == "embedding" else "LLM_MODEL"
    specific_var = (
        f"{provider.upper()}_EMBEDDING_MODEL"
        if role == "embedding"
        else f"{provider.upper()}_LLM_MODEL"
    )
    model = (os.getenv(generic_var) or "").strip() or (
        os.getenv(specific_var) or ""
    ).strip()
    return model or DEFAULT_MODELS[provider][role]


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "si", "sì", "on"}


def _parse_int(name: str, default: int, minimum: int = 1, maximum: int | None = None) -> int:
    raw = (os.getenv(name) or str(default)).strip()
    try:
        value = int(raw)
        if value < minimum or (maximum is not None and value > maximum):
            raise ValueError
        return value
    except ValueError as exc:
        bound = f"[{minimum}, {maximum}]" if maximum is not None else f">= {minimum}"
        raise ConfigurationError(
            f"{name}='{raw}' non valido: deve essere un intero {bound}."
        ) from exc


def _parse_float(
    name: str, default: float, minimum: float, maximum: float
) -> float:
    raw = (os.getenv(name) or str(default)).strip()
    try:
        value = float(raw)
        if not minimum <= value <= maximum:
            raise ValueError
        return value
    except ValueError as exc:
        raise ConfigurationError(
            f"{name}='{raw}' non valido: deve essere compreso tra {minimum} e {maximum}."
        ) from exc


def load_settings(
    *,
    env_path: Path | None = None,
    require_embedding: bool = True,
    require_llm: bool = True,
) -> Settings:
    """Carica e valida la configurazione da `.env` e variabili d'ambiente."""
    resolved_env_path = env_path or (PROJECT_ROOT / ".env")
    if resolved_env_path.exists():
        load_dotenv(dotenv_path=resolved_env_path, override=False)

    fallback_provider = (os.getenv("PROVIDER") or "gemini").strip().lower()
    embedding_provider = (
        (os.getenv("EMBEDDING_PROVIDER") or fallback_provider).strip().lower()
    )
    llm_provider = (os.getenv("LLM_PROVIDER") or fallback_provider).strip().lower()

    for label, prov in (
        ("EMBEDDING_PROVIDER", embedding_provider),
        ("LLM_PROVIDER", llm_provider),
    ):
        if prov not in SUPPORTED_PROVIDERS:
            raise ConfigurationError(
                f"{label}='{prov}' non valido. Valori consentiti: {', '.join(SUPPORTED_PROVIDERS)}."
            )

    embedding_key = (
        _resolve_provider_api_key(embedding_provider, resolved_env_path)
        if require_embedding
        else ""
    )
    llm_key = (
        _resolve_provider_api_key(llm_provider, resolved_env_path)
        if require_llm
        else ""
    )

    chunk_max_chars = _parse_int("RAG_CHUNK_MAX_CHARS", 950, minimum=200, maximum=4000)
    chunk_overlap_chars = _parse_int(
        "RAG_CHUNK_OVERLAP_CHARS", 90, minimum=0, maximum=chunk_max_chars - 1
    )

    return Settings(
        embedding_provider=embedding_provider,
        llm_provider=llm_provider,
        embedding_model=_resolve_model(embedding_provider, "embedding"),
        llm_model=_resolve_model(llm_provider, "llm"),
        embedding_api_key=embedding_key,
        llm_api_key=llm_key,
        openai_base_url=_validate_openai_base_url(os.getenv("OPENAI_BASE_URL")),
        top_k=_parse_int("RAG_TOP_K", 3, minimum=1, maximum=20),
        temperature=_parse_float("LLM_TEMPERATURE", 0.0, 0.0, 2.0),
        max_output_tokens=_parse_int("RAG_MAX_OUTPUT_TOKENS", 330, minimum=32, maximum=4096),
        max_context_chars=_parse_int("RAG_MAX_CONTEXT_CHARS", 2600, minimum=400, maximum=24000),
        min_vector_score=_parse_float("RAG_MIN_VECTOR_SCORE", 0.635, 0.0, 1.0),
        min_bm25_score=_parse_float("RAG_MIN_BM25_SCORE", 3.5, 0.0, 100.0),
        max_chunks_per_file=_parse_int("RAG_MAX_CHUNKS_PER_FILE", 2, minimum=1, maximum=10),
        chunk_max_chars=chunk_max_chars,
        chunk_overlap_chars=chunk_overlap_chars,
        enable_cache=_parse_bool(os.getenv("RAG_ENABLE_CACHE"), True),
        cache_similarity_threshold=_parse_float("RAG_CACHE_SIMILARITY", 0.96, 0.5, 1.0),
        cache_ttl_seconds=_parse_int("RAG_CACHE_TTL_SECONDS", 604800, minimum=60),
        cache_max_entries=_parse_int("RAG_CACHE_MAX_ENTRIES", 1000, minimum=10),
        http_timeout_seconds=_parse_float("RAG_HTTP_TIMEOUT_SECONDS", 30.0, 1.0, 300.0),
        max_retries=_parse_int("RAG_MAX_RETRIES", 4, minimum=1, maximum=10),
        max_query_chars=_parse_int("RAG_MAX_QUERY_CHARS", 1000, minimum=20, maximum=4000),
        max_doc_bytes=_parse_int("RAG_MAX_DOC_BYTES", 2_097_152, minimum=1024),
        log_level=(os.getenv("RAG_LOG_LEVEL") or "INFO").strip().upper(),
        log_format=(os.getenv("RAG_LOG_FORMAT") or "json").strip().lower(),
    )
