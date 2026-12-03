# Release Notes — Piattaforma Auth v2.4

**Data rilascio:** 2026-10-15  
**Componenti interessati:** `auth-gateway`, `auth-worker`, `SVL` (Session Validation Layer)

La versione **v2.4** introduce il completamento della migrazione dei worker su Kubernetes, nuove validazioni obbligatorie sulla durata dei token di sessione e miglioramenti di osservabilità verso la **BCP** (`Billing Core Pipeline`).

## Cambiamenti rispetto alla v2.3 (Breaking Changes e Deprecazioni)

### Deprecazione di `systemctl restart auth-worker`

A partire dalla **v2.4**, `auth-worker` viene distribuito esclusivamente come Deployment Kubernetes nel namespace `auth` e non è più gestito tramite `systemd` su host VM.

- **Comando deprecato (v2.3):** `systemctl restart auth-worker` è **deprecato** e non deve più essere utilizzato nella versione v2.4 (produce errore `Unit auth-worker.service not found` sui nodi aggiornati).
- **Nuovo comando obbligatorio (v2.4):** per riavviare i worker nella versione aggiornata v2.4 utilizzare:

```bash
kubectl rollout restart deployment/auth-worker -n auth
kubectl rollout status deployment/auth-worker -n auth --timeout=120s
```

### Nuova variabile obbligatoria `TOKEN_TTL_SECONDS`

Con la v2.4 viene introdotta la variabile d'ambiente obbligatoria **`TOKEN_TTL_SECONDS`** per il controllo del tempo di vita dei token emessi e verificati dal Session Validation Layer (`SVL`):

- **Obbligatorietà:** richiesta all'avvio di `auth-gateway` e `auth-worker` (in assenza della chiave in ConfigMap, il container fallisce il bootstrap con exit code `2`).
- **Valore di default:** `900` (15 minuti).
- **Range consentito:** da **`60`** a **`3600`** secondi (inclusi). Qualsiasi valore `< 60` o `> 3600` viene rifiutato in fase di validazione della configurazione all'avvio.

Esempio di configurazione nei manifest v2.4:

```yaml
env:
  - name: ENV_TARGET
    value: "prod"
  - name: TOKEN_TTL_SECONDS
    value: "900"
```

## Miglioramenti e correzioni minori nella v2.4

- Aggiunta esportazione automatica della metrica `p99_latency_ms` per le chiamate verso `billing-core` e per le validazioni `SVL`.
- Migliorata la propagazione dell'errore `GW_504_UP` nei log strutturati JSON di `auth-gateway`, includendo il valore attivo di `BILLING_TIMEOUT_MS`.
- Ridotta la latenza media di handshake sul pool PostgreSQL in fase di picco, mantenendo invariata la gestione del parametro `MAX_DB_CONN`.

## Checklist di aggiornamento da v2.3 a v2.4

1. Verificare di avere `KUBECTL_VERSION >= 1.29` (vedi `manuale-deploy.md`).
2. Aggiungere `TOKEN_TTL_SECONDS` (default `900`, range `60–3600`) nelle ConfigMap di `staging` e `prod` prima del deploy (ricordando l'approvazione di almeno due maintainer per modifiche in `prod`).
3. Aggiornare eventuali runbook operativi sostituendo `systemctl restart auth-worker` con `kubectl rollout restart deployment/auth-worker -n auth`.
