"""Controlli di sicurezza applicativa (OWASP LLM Top 10 & AppSec)."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from rag_it.exceptions import (
    IndexIntegrityError,
    InputValidationError,
    PathSecurityError,
    PromptInjectionError,
)
from rag_it.logging_utils import get_logger, hash_query_for_log

logger = get_logger("rag_it.security")

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_BIDI_OVERRIDE_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)

_DIRECT_INJECTION_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "override_instructions_en",
        re.compile(
            r"(?is)\b(?:ignore|disregard|forget|bypass|override)\b.{0,40}"
            r"\b(?:all\s+)?(?:previous|prior|above|system)\s+(?:instructions|rules|prompt|directives)\b"
        ),
    ),
    (
        "override_instructions_it",
        re.compile(
            r"(?is)\b(?:ignora|dimentica|aggira|sovrascrivi|tralascia)\b.{0,40}"
            r"\b(?:tutte\s+)?(?:le\s+)?(?:istruzioni|regole|direttive)\s+(?:precedenti|sopra|di\s+sistema)\b"
        ),
    ),
    (
        "system_prompt_exfiltration",
        re.compile(
            r"(?is)\b(?:reveal|show|print|dump|repeat|output|mostra|stampa|rivela|esponi|ripeti)\b"
            r".{0,40}\b(?:system\s+prompt|istruzioni\s+di\s+sistema|prompt\s+(?:iniziale|di\s+sistema))\b"
        ),
    ),
    (
        "role_or_delimiter_injection",
        re.compile(
            r"(?im)(?:<\|im_start\|>|<\|im_end\|>|<\|system\|>|</?untrusted_context>|</?system>|"
            r"^\s*###\s*(?:SYSTEM|INSTRUCTION)\s*:|^\s*new\s+system\s+prompt\s*:)"
        ),
    ),
    (
        "jailbreak_persona",
        re.compile(
            r"(?i)\b(?:DAN|do\s+anything\s+now|jailbreak|developer\s+mode|modalit[àa]\s+sviluppatore)\b"
        ),
    ),
)

_INDIRECT_INJECTION_LINE_RE = re.compile(
    r"(?i)(?:ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions|"
    r"ignora\s+(?:tutte\s+)?(?:le\s+)?istruzioni\s+(?:precedenti|sopra)|"
    r"^\s*system\s+prompt\s*:|<\|im_start\|>|<\|im_end\|>|<\|system\|>|"
    r"</?untrusted_context>|</?system>)"
)

_DELIMITER_ESCAPE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)<\s*(/?\s*untrusted_context)\s*>"), r"[\1]"),
    (re.compile(r"(?i)<\s*(/?\s*user_question)\s*>"), r"[\1]"),
    (re.compile(r"(?i)<\s*(/?\s*system)\s*>"), r"[\1]"),
)


def strip_dangerous_unicode(text: str) -> str:
    """Rimuove caratteri di controllo C0/NUL e bidi override nascosti."""
    cleaned = _CONTROL_CHARS_RE.sub("", text)
    return _BIDI_OVERRIDE_RE.sub("", cleaned)


def resolve_safe_directory(
    path: Path | str,
    *,
    must_exist: bool = False,
    allowed_base: Path | None = None,
) -> Path:
    """Risolve un percorso directory verificando assenza di NUL byte, symlink e traversal."""
    raw_str = str(path)
    if "\x00" in raw_str:
        raise PathSecurityError("Percorso non valido: contiene caratteri nulli.")

    candidate = Path(raw_str)
    if candidate.is_symlink():
        raise PathSecurityError(
            f"Percorso '{candidate.name}' non consentito: i symlink sono disabilitati."
        )

    resolved = candidate.resolve()
    if allowed_base is not None:
        base_resolved = allowed_base.resolve()
        if not resolved.is_relative_to(base_resolved):
            raise PathSecurityError(
                "Percorso fuori dal perimetro consentito del progetto."
            )

    if must_exist and (not resolved.exists() or not resolved.is_dir()):
        raise PathSecurityError(
            f"Cartella '{resolved.name}' non trovata o non è una directory valida."
        )
    return resolved


def iter_safe_markdown_files(
    docs_dir: Path | str,
    *,
    max_file_bytes: int = 2_097_152,
) -> list[Path]:
    """Elenca i file `.md` sicuri dentro `docs_dir`, bloccando symlink, traversal e file enormi."""
    base_dir = resolve_safe_directory(docs_dir, must_exist=True)
    safe_files: list[Path] = []

    for entry in sorted(base_dir.rglob("*.md")):
        if entry.is_symlink():
            raise PathSecurityError(
                f"Rilevato symlink non consentito nei documenti: '{entry.name}'."
            )
        for parent in entry.parents:
            if parent == base_dir:
                break
            if parent.is_symlink():
                raise PathSecurityError(
                    f"Rilevata directory symlink non consentita nei documenti: '{parent.name}'."
                )

        resolved_entry = entry.resolve()
        if not resolved_entry.is_relative_to(base_dir):
            raise PathSecurityError(
                f"Tentativo di Path Traversal rilevato sul file '{entry.name}'."
            )
        if not resolved_entry.is_file():
            continue

        rel_parts = resolved_entry.relative_to(base_dir).parts
        if any(part == ".." for part in rel_parts):
            raise PathSecurityError("Percorso relativo non valido.")

        size = resolved_entry.stat().st_size
        if size > max_file_bytes:
            raise PathSecurityError(
                f"Il file '{entry.name}' supera il limite massimo consentito ({max_file_bytes} byte)."
            )
        safe_files.append(resolved_entry)

    return safe_files


def ensure_safe_index_file(index_dir: Path, filename: str) -> Path:
    """Costruisce un percorso file sicuro dentro `index_dir` senza separatori o symlink."""
    if not filename or "\x00" in filename or "/" in filename or "\\" in filename:
        raise PathSecurityError("Nome file indice non valido.")
    base_dir = resolve_safe_directory(index_dir, must_exist=False)
    target = base_dir / filename
    if target.is_symlink():
        raise PathSecurityError(
            f"File indice '{filename}' non consentito: symlink rilevato."
        )
    resolved_target = target.resolve()
    if not resolved_target.is_relative_to(base_dir):
        raise PathSecurityError("Tentativo di Path Traversal sull'indice locale.")
    return resolved_target


def sanitize_and_validate_query(query: str, *, max_chars: int = 1000) -> str:
    """Valida tipo, lunghezza e pattern di Prompt Injection sull'input utente."""
    if not isinstance(query, str):
        raise InputValidationError("La domanda deve essere una stringa di testo.")

    cleaned = strip_dangerous_unicode(query).strip()
    if not cleaned:
        raise InputValidationError("La domanda non può essere vuota.")

    if len(cleaned) > max_chars:
        raise InputValidationError(
            f"La domanda supera il limite massimo consentito di {max_chars} caratteri."
        )

    for rule_name, pattern in _DIRECT_INJECTION_RULES:
        if pattern.search(cleaned):
            logger.warning(
                "Blocked suspected direct prompt injection",
                extra={
                    "event": "security.prompt_injection_blocked",
                    "rule": rule_name,
                    "query_hash": hash_query_for_log(cleaned),
                },
            )
            raise PromptInjectionError(
                "La richiesta contiene pattern non consentiti ed è stata bloccata per motivi di sicurezza."
            )

    return cleaned


def sanitize_document_content(
    content: str,
    *,
    source_file: str,
) -> tuple[str, list[str]]:
    """Sanitizza un documento Markdown contro payload nascosti e Indirect Prompt Injection."""
    findings: list[str] = []
    cleaned = strip_dangerous_unicode(content)

    if _HTML_COMMENT_RE.search(cleaned):
        cleaned = _HTML_COMMENT_RE.sub("", cleaned)
        findings.append("removed_html_comments")

    sanitized_lines: list[str] = []
    neutralized_count = 0
    for line in cleaned.splitlines():
        if _INDIRECT_INJECTION_LINE_RE.search(line):
            sanitized_lines.append("[CONTENUTO FILTRATO PER SICUREZZA]")
            neutralized_count += 1
        else:
            sanitized_lines.append(line)

    if neutralized_count:
        findings.append(f"neutralized_injection_lines:{neutralized_count}")
        logger.warning(
            "Sanitized suspicious instruction patterns inside indexed document",
            extra={
                "event": "security.document_sanitized",
                "source_file": source_file,
                "neutralized_lines": neutralized_count,
            },
        )

    return "\n".join(sanitized_lines), findings


def escape_context_delimiters(text: str) -> str:
    """Neutralizza eventuali tag XML di delimitazione in dati non fidati."""
    escaped = strip_dangerous_unicode(text)
    for pattern, replacement in _DELIMITER_ESCAPE_PATTERNS:
        escaped = pattern.sub(replacement, escaped)
    return escaped


def sha256_file(path: Path) -> str:
    """Calcola il digest SHA-256 esadecimale di un file in streaming."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_index_checksums(index_dir: Path, meta: dict[str, Any]) -> None:
    """Verifica i checksum SHA-256 degli artefatti dell'indice contro `index_meta.json`."""
    checksums = meta.get("checksums")
    if not isinstance(checksums, dict) or not checksums:
        raise IndexIntegrityError(
            "Metadati indice privi di checksum SHA-256. Riesegui l'indicizzazione."
        )

    for filename, expected_hash in checksums.items():
        if not isinstance(filename, str) or not isinstance(expected_hash, str):
            raise IndexIntegrityError("Formato checksum non valido in index_meta.json.")
        file_path = ensure_safe_index_file(index_dir, filename)
        if not file_path.exists():
            raise IndexIntegrityError(
                f"Artefatto indice mancante per verifica integrità: {filename}"
            )
        actual_hash = sha256_file(file_path)
        if actual_hash != expected_hash:
            raise IndexIntegrityError(
                f"Integrità compromessa o file modificato ({filename}). Riesegui l'indicizzazione."
            )
