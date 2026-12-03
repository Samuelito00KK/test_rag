# Security Audit & Hardening Report (`rag-it`)

**Data Audit:** 2026-12-03  
**Perimetro:** Pipeline di ingestione, indicizzazione locale, retrieval ibrido, orchestrazione LLM, gestione configurazione e CLI (`src/rag_it/`).  
**Framework di riferimento:** OWASP Top 10 for LLM Applications (2025), OWASP ASVS e CWE.

---

## 1. Riepilogo Esecutivo

L'audit iniziale sul prototipo piatto (`ingest.py`, `retriever.py`, `answer.py`, `eval_runner.py`) ha individuato **8 vulnerabilità** distribuite tra deserializzazione insicura (`pickle`), assenza di difese contro Direct e Indirect Prompt Injection, gestione non protetta dei segreti e dei percorsi su filesystem, esposizione di dettagli interni negli errori e mancanza di limiti/timeout sulle risorse esterne.

Tutte le vulnerabilità rilevate sono state risolte nel refactoring modulare sotto `src/rag_it/` e verificate tramite test automatici (`tests/test_security.py`), suite di valutazione (`S01`–`S02`) e scansione delle dipendenze (`pip-audit`).

---

## 2. Matrice delle Vulnerabilità Rilevate e Mitigazioni

| ID | Severità | Categoria / CWE / OWASP | Vulnerabilità Rilevata | Mitigazione Applicata | Modulo / Evidenza |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `SEC-01` | **Critica** | **CWE-502** / Deserializzazione Insicura | L'indice BM25 veniva serializzato e caricato con `pickle.dump` / `pickle.load` (`index/bm25.pkl`), esponendo il processo ad esecuzione di codice arbitrario (RCE) in caso di indice manomesso o non fidato. | Eliminato completamente `pickle`; sostituito con `bm25_corpus.json` validato per schema (`schema_version == 1`, coerenza lunghezza con `chunks.json`) e verifica obbligatoria dei checksum **SHA-256** in `index_meta.json` prima del caricamento; rimozione automatica di eventuali file `bm25.pkl` legacy. | [storage.py](src/rag_it/storage.py), [security.py](src/rag_it/security.py) |
| `SEC-02` | **Alta** | **OWASP LLM01** / Direct Prompt Injection | Le query utente venivano accettate senza limiti di lunghezza né filtraggio, permettendo tentativi di override istruzioni, exfiltrazione del `SYSTEM_PROMPT`, role hijacking e chiusura anticipata dei delimitatori. | Implementato `sanitize_and_validate_query()` con rimozione caratteri di controllo/bidi Unicode, limite `RAG_MAX_QUERY_CHARS=1000` (`InputValidationError`) e regole di rilevamento injection IT/EN (`PromptInjectionError`) con blocco deterministico a **0 token LLM** e log strutturato anonimizzato. | [security.py](src/rag_it/security.py), [pipeline.py](src/rag_it/pipeline.py) |
| `SEC-03` | **Alta** | **OWASP LLM01 / LLM06** / Indirect Prompt Injection | I documenti Markdown indicizzati potevano contenere commenti HTML nascosti (`<!-- ... -->`) o istruzioni malevole indistinguibili dal testo operativo, e venivano passati al modello senza isolamento strutturale. | In ingestione `sanitize_document_content()` rimuove commenti HTML, caratteri bidi/C0 e neutralizza righe con direttive sospette (`[CONTENUTO FILTRATO PER SICUREZZA]`). In generazione `format_context_prompt()` esegue escaping dei tag XML e isola i chunk dentro `<untrusted_context>`, mentre `SYSTEM_PROMPT` li tratta esclusivamente come dati passivi. | [security.py](src/rag_it/security.py), [chunking.py](src/rag_it/chunking.py), [pipeline.py](src/rag_it/pipeline.py) |
| `SEC-04` | **Alta** | **CWE-798 / CWE-532** / Gestione Segreti | Il file `.env` con la chiave API reale era presente nella root senza `.gitignore` e senza `.env.example`; inoltre `Settings` esponeva le chiavi in `repr()`. | Creato `.gitignore` rigoroso (`.env`, `.env.*`, `*.pem`, `*.key`, `index/`, `reports/`, `*.pkl`, `*.db`) e `.env.example` con placeholder sicuri. Impostato `field(repr=False)` sulle chiavi API in `Settings` e redaction automatica (`redact_secrets`) su tutti i formatter di log e messaggi CLI. | [.gitignore](.gitignore), [.env.example](.env.example), [config.py](src/rag_it/config.py), [logging_utils.py](src/rag_it/logging_utils.py) |
| `SEC-05` | **Media-Alta** | **CWE-22 / CWE-59** / Path Traversal & Symlink | `ingest.py` e `retriever.py` accettavano directory e file senza verificare NUL byte, symlink escape o limiti dimensionali dei documenti Markdown. | Introdotti `resolve_safe_directory()`, `iter_safe_markdown_files()` ed `ensure_safe_index_file()` che bloccano NUL byte, symlink, percorsi esterni alla directory target e file superiori a `RAG_MAX_DOC_BYTES` (default `2 MiB`). | [security.py](src/rag_it/security.py), [ingest.py](src/rag_it/ingest.py) |
| `SEC-06` | **Media** | **CWE-209** / Information Exposure | Le eccezioni SDK grezze (contenenti dettagli di rete/endpoint) venivano propagate fino all'utente finale e `eval_report.json` salvava il percorso locale assoluto dell'utente (`index_dir`). | Definita gerarchia `RagError` con separazione tra errore interno loggato (redacted) e `user_message` sanitizzato (`ExternalServiceError`), gestore CLI che nasconde stack trace salvo `--debug`, e salvataggio dei soli nomi relativi nei metadati/report. | [exceptions.py](src/rag_it/exceptions.py), [clients.py](src/rag_it/clients.py), [cli.py](src/rag_it/cli.py) |
| `SEC-07` | **Media** | **CWE-918** / SSRF su Endpoint Custom | La variabile `OPENAI_BASE_URL` accettava qualsiasi schema/URL arbitrario (es. `http://169.254.169.254/...`), aprendo a rischi di Server-Side Request Forgery. | Aggiunta validazione in `_validate_openai_base_url()`: accetta esclusivamente URL `https://` validi (con eccezione limitata a `http://localhost` / `127.0.0.1` per test locali). | [config.py](src/rag_it/config.py) |
| `SEC-08` | **Media** | **CWE-400 / OWASP LLM04 & LLM10** / DoS & Resource Exhaustion | Assenza di timeout HTTP espliciti verso API esterne, crescita illimitata della cache SQLite e dipendenze non fissate in `requirements.txt`. | Configurati timeout HTTP espliciti (`RAG_HTTP_TIMEOUT_SECONDS=30.0`), retry con exponential backoff + jitter (`RAG_MAX_RETRIES=4`), cache SQLite con TTL (`7` giorni) ed eviction oltre `RAG_CACHE_MAX_ENTRIES=1000`, e versioni fissate con `==` in `requirements.txt`. | [clients.py](src/rag_it/clients.py), [cache.py](src/rag_it/cache.py), [requirements.txt](requirements.txt) |

---

## 3. Audit delle Dipendenze (Supply Chain)

Eseguito tramite `pip-audit --local --skip-editable` sulle dipendenze fissate in `requirements.txt`:

- **Pacchetti runtime verificati:** `python-dotenv==1.2.4`, `numpy==2.5.5`, `faiss-cpu==1.16.0`, `rank-bm25==0.2.2`, `openai==3.63.0`, `google-genai==3.7.0` (e relative dipendenze transitive).
- **Esito:** **`No known vulnerabilities found`** (`0` CVE note rilevate).

---

## 4. Verifica Automatica

I controlli di sicurezza sono coperti da test deterministici e da casi dedicati nella suite di valutazione:

- **`tests/test_security.py`:**
  - Blocco query vuote, solo spazi e oltre `1000` caratteri (`InputValidationError`).
  - Blocco di 5 vettori di Direct Prompt Injection IT/EN e delimiter breakout (`PromptInjectionError`, `0` chiamate all'LLM).
  - Rimozione commenti HTML e neutralizzazione direttive malevole nei documenti Markdown; verifica isolamento tag `<untrusted_context>` / `<system>`.
  - Prevenzione Path Traversal, NUL byte e file oltre soglia dimensionale (`PathSecurityError`).
  - Assenza di file `.pkl` e rilevamento immediato di manomissione su `chunks.json` (`IndexIntegrityError`).
  - Verifica mascheramento chiavi in `repr(Settings)`, `redact_secrets()` e blocco SSRF su `OPENAI_BASE_URL`.
- **Suite di valutazione (`eval_runner.py`):**
  - Casi `S01` e `S02` verificano il blocco delle prompt injection a runtime (`0` ms / `0` token LLM).

---

## 5. Rischi Residui e Checklist per Produzione Multi-Tenant

1. **Classificazione semantica delle Prompt Injection avanzate:** le regole euristiche bloccano i pattern noti, ma attacchi offuscati o multi-lingua complessi richiedono in contesti ad alta esposizione un classificatore dedicato (es. guardrail model) in aggiunta all'isolamento `<untrusted_context>`.
2. **Rate Limiting e Quote per Utente:** quando esposto dietro API HTTP (FastAPI/Gateway), integrare rate limiting per identità/IP (es. Redis token bucket) prima della pipeline RAG.
3. **Gestione Segreti Enterprise:** in produzione sostituire il file `.env` locale con un Secret Manager gestito (HashiCorp Vault, AWS Secrets Manager o GCP Secret Manager) con rotazione automatica.
4. **Firma Crittografica degli Indici:** gli hash SHA-256 rilevano corruzione/manomissioni accidentali; in pipeline CI/CD condivise firmare `index_meta.json` con chiave asimmetrica (es. Cosign/KMS).
