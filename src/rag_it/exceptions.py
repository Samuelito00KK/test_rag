"""Gerarchia di eccezioni con separazione tra messaggio utente e dettagli interni."""

from __future__ import annotations


class RagError(Exception):
    """Eccezione base della pipeline RAG."""

    default_user_message = "Si è verificato un errore interno nella pipeline RAG."

    def __init__(self, message: str, *, user_message: str | None = None) -> None:
        super().__init__(message)
        self.user_message = user_message or message


class ConfigurationError(RagError):
    """Errore di configurazione (.env, chiave API o parametri non validi)."""


class IndexNotFoundError(RagError):
    """Indice locale mancante o incompleto su disco."""


class IndexMismatchError(RagError):
    """Indice su disco generato con provider o modello di embedding diverso."""


class IndexIntegrityError(RagError):
    """Violazione di integrità o checksum non valido sugli artefatti dell'indice."""


class IngestionError(RagError):
    """Errore durante la lettura o la segmentazione dei documenti."""


class SecurityError(RagError):
    """Errore di sicurezza (input non valido, prompt injection o path traversal)."""


class InputValidationError(SecurityError):
    """Input utente vuoto, malformato o oltre i limiti consentiti."""


class PromptInjectionError(SecurityError):
    """Tentativo di Prompt Injection rilevato nell'input utente."""


class PathSecurityError(SecurityError):
    """Percorso non sicuro, symlink non consentito o tentativo di Path Traversal."""


class ExternalServiceError(RagError):
    """Errore verso provider esterni (OpenAI / Gemini) con messaggio sanitizzato."""

    default_user_message = (
        "Servizio AI temporaneamente non disponibile o richiesta non riuscita. "
        "Riprova tra qualche istante."
    )

    def __init__(self, internal_message: str, *, user_message: str | None = None) -> None:
        super().__init__(
            internal_message,
            user_message=user_message or self.default_user_message,
        )
