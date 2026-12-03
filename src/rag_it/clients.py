"""Client LLM ed Embedding thread-safe con timeout HTTP espliciti e retry + jitter."""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from rag_it.config import Settings
from rag_it.exceptions import ConfigurationError, ExternalServiceError
from rag_it.logging_utils import get_logger, redact_secrets

logger = get_logger("rag_it.clients")

_TRANSIENT_MARKERS = (
    "429",
    "500",
    "502",
    "503",
    "504",
    "UNAVAILABLE",
    "RESOURCE_EXHAUSTED",
    "DEADLINE_EXCEEDED",
    "TIMEOUT",
    "TIMED OUT",
    "CONNECTION",
    "RATE_LIMIT",
)


@dataclass(frozen=True)
class TokenUsage:
    """Conteggio dei token consumati dalla chiamata LLM."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None

    def to_dict(self) -> dict[str, int | None]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
        }


def normalize_vectors(vectors: np.ndarray) -> np.ndarray:
    """Normalizza L2 i vettori per usare IndexFlatIP come similarità coseno esatta."""
    arr = np.asarray(vectors, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms = np.where(norms == 0.0, 1.0, norms)
    return arr / norms


def _is_transient_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    msg = str(exc).upper()
    return any(marker in msg for marker in _TRANSIENT_MARKERS)


def _compute_backoff_seconds(attempt: int) -> float:
    base = min(16.0, 1.5 * (2.0 ** attempt))
    return base + random.uniform(0.05, 0.45)


def _build_gemini_client(api_key: str, timeout_seconds: float) -> Any:
    from google import genai
    from google.genai import types

    timeout_ms = max(1000, int(timeout_seconds * 1000))
    try:
        return genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=timeout_ms),
        )
    except TypeError:
        return genai.Client(api_key=api_key)


class EmbeddingClient:
    """Client thread-safe per calcolare embedding tramite OpenAI o Google Gemini."""

    def __init__(self, settings: Settings) -> None:
        self.provider = settings.embedding_provider
        self.model = settings.embedding_model
        self.timeout_seconds = settings.http_timeout_seconds
        self.max_retries = settings.max_retries
        self._api_key = settings.embedding_api_key
        self._openai_base_url = settings.openai_base_url
        self._client: Any = None
        self._client_lock = threading.Lock()

    def _get_client(self) -> Any:
        with self._client_lock:
            if self._client is not None:
                return self._client

            if self.provider == "openai":
                from openai import OpenAI

                self._client = OpenAI(
                    api_key=self._api_key,
                    base_url=self._openai_base_url,
                    timeout=self.timeout_seconds,
                    max_retries=0,
                )
            elif self.provider == "gemini":
                self._client = _build_gemini_client(self._api_key, self.timeout_seconds)
            else:
                raise ConfigurationError(
                    f"Provider embedding non supportato: {self.provider}"
                )
            return self._client

    def embed_texts(
        self,
        texts: list[str],
        batch_size: int = 32,
        max_retries: int | None = None,
    ) -> np.ndarray:
        """Genera embedding normalizzati L2 con retry backoff + jitter."""
        if not texts:
            raise ValueError("La lista di testi da vettorializzare è vuota.")

        retries = max_retries if max_retries is not None else self.max_retries
        client = self._get_client()
        all_vectors: list[list[float]] = []

        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            last_exc: Exception | None = None
            for attempt in range(retries):
                try:
                    if self.provider == "openai":
                        response = client.embeddings.create(model=self.model, input=batch)
                        ordered = sorted(response.data, key=lambda item: item.index)
                        all_vectors.extend(item.embedding for item in ordered)
                    elif self.provider == "gemini":
                        response = client.models.embed_content(
                            model=self.model, contents=batch
                        )
                        all_vectors.extend(list(item.values) for item in response.embeddings)
                    break
                except ConfigurationError:
                    raise
                except Exception as exc:
                    last_exc = exc
                    safe_err = redact_secrets(str(exc), (self._api_key,))
                    if _is_transient_error(exc) and attempt < retries - 1:
                        delay = _compute_backoff_seconds(attempt)
                        logger.warning(
                            "Transient embedding error, retrying",
                            extra={
                                "event": "embedding.retry",
                                "provider": self.provider,
                                "attempt": attempt + 1,
                                "delay_s": round(delay, 2),
                                "error": safe_err,
                            },
                        )
                        time.sleep(delay)
                        continue
                    logger.error(
                        "Embedding call failed",
                        extra={
                            "event": "embedding.error",
                            "provider": self.provider,
                            "model": self.model,
                            "error": safe_err,
                        },
                    )
                    raise ExternalServiceError(
                        f"Embedding failure ({self.provider}/{self.model}): {safe_err}",
                        user_message=(
                            f"Servizio embedding ({self.provider}) temporaneamente non disponibile "
                            "o configurazione non valida."
                        ),
                    ) from exc
            else:
                safe_last = redact_secrets(str(last_exc), (self._api_key,))
                raise ExternalServiceError(
                    f"Embedding retries exhausted ({self.provider}/{self.model}): {safe_last}"
                )

        return normalize_vectors(np.array(all_vectors, dtype=np.float32))

    def embed_query(self, query: str) -> np.ndarray:
        """Genera l'embedding normalizzato L2 per una singola query."""
        return self.embed_texts([query], batch_size=1)


class LLMClient:
    """Client thread-safe per la generazione risposte via OpenAI o Google Gemini."""

    def __init__(self, settings: Settings) -> None:
        self.provider = settings.llm_provider
        self.model = settings.llm_model
        self.temperature = settings.temperature
        self.max_output_tokens = settings.max_output_tokens
        self.timeout_seconds = settings.http_timeout_seconds
        self.max_retries = settings.max_retries
        self._api_key = settings.llm_api_key
        self._openai_base_url = settings.openai_base_url
        self._client: Any = None
        self._client_lock = threading.Lock()

    def _get_client(self) -> Any:
        with self._client_lock:
            if self._client is not None:
                return self._client

            if self.provider == "openai":
                from openai import OpenAI

                self._client = OpenAI(
                    api_key=self._api_key,
                    base_url=self._openai_base_url,
                    timeout=self.timeout_seconds,
                    max_retries=0,
                )
            elif self.provider == "gemini":
                self._client = _build_gemini_client(self._api_key, self.timeout_seconds)
            else:
                raise ConfigurationError(f"Provider LLM non supportato: {self.provider}")
            return self._client

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        max_retries: int | None = None,
    ) -> tuple[str, TokenUsage]:
        """Esegue la chiamata LLM con timeout, max_output_tokens e retry backoff + jitter."""
        retries = max_retries if max_retries is not None else self.max_retries
        client = self._get_client()
        last_exc: Exception | None = None

        for attempt in range(retries):
            try:
                if self.provider == "openai":
                    response = client.chat.completions.create(
                        model=self.model,
                        temperature=self.temperature,
                        max_tokens=self.max_output_tokens,
                        messages=[
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                    )
                    usage_obj = getattr(response, "usage", None)
                    usage = TokenUsage(
                        input_tokens=getattr(usage_obj, "prompt_tokens", None),
                        output_tokens=getattr(usage_obj, "completion_tokens", None),
                        total_tokens=getattr(usage_obj, "total_tokens", None),
                    )
                    return (response.choices[0].message.content or "").strip(), usage

                if self.provider == "gemini":
                    from google.genai import types

                    response = client.models.generate_content(
                        model=self.model,
                        contents=user_prompt,
                        config=types.GenerateContentConfig(
                            system_instruction=system_prompt,
                            temperature=self.temperature,
                            max_output_tokens=self.max_output_tokens,
                        ),
                    )
                    meta = getattr(response, "usage_metadata", None)
                    usage = TokenUsage(
                        input_tokens=getattr(meta, "prompt_token_count", None),
                        output_tokens=getattr(meta, "candidates_token_count", None),
                        total_tokens=getattr(meta, "total_token_count", None),
                    )
                    return (response.text or "").strip(), usage

                raise ConfigurationError(f"Provider LLM non supportato: {self.provider}")
            except ConfigurationError:
                raise
            except Exception as exc:
                last_exc = exc
                safe_err = redact_secrets(str(exc), (self._api_key,))
                if _is_transient_error(exc) and attempt < retries - 1:
                    delay = _compute_backoff_seconds(attempt)
                    logger.warning(
                        "Transient LLM error, retrying",
                        extra={
                            "event": "llm.retry",
                            "provider": self.provider,
                            "attempt": attempt + 1,
                            "delay_s": round(delay, 2),
                            "error": safe_err,
                        },
                    )
                    time.sleep(delay)
                    continue
                logger.error(
                    "LLM generation failed",
                    extra={
                        "event": "llm.error",
                        "provider": self.provider,
                        "model": self.model,
                        "error": safe_err,
                    },
                )
                raise ExternalServiceError(
                    f"LLM failure ({self.provider}/{self.model}): {safe_err}",
                    user_message=(
                        f"Servizio LLM ({self.provider}) temporaneamente non disponibile "
                        "o risposta non generabile al momento."
                    ),
                ) from exc

        safe_last = redact_secrets(str(last_exc), (self._api_key,))
        raise ExternalServiceError(
            f"LLM retries exhausted ({self.provider}/{self.model}): {safe_last}"
        )
