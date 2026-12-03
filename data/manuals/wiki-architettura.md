# Wiki Architettura e Regole Operative

Questo documento definisce i componenti logici, il glossario delle sigle ufficiali e le regole di governance operativa della piattaforma di autenticazione e billing.

## Architettura ad alto livello

La piattaforma è strutturata attorno a tre macro-componenti principali distribuiti su Kubernetes nel namespace `auth` e nel namespace `billing`:

1. **`auth-gateway`**: punto di ingresso HTTP/gRPC che gestisce l'autenticazione delle richieste, il rate-check di sessione tramite `SVL` e la verifica dello stato commerciale tramite `BCP`.
2. **`auth-worker`**: worker asincroni (nella versione `v2.4` gestiti come Deployment Kubernetes nel namespace `auth`) dedicati alla pulizia delle sessioni scadute, rotazione chiavi e sincronizzazioni periodiche verso PostgreSQL.
3. **`billing-core`**: microservizio di dominio responsabile della validazione dello stato di fatturazione e delle quote operative degli account.

```text
Client ---> [ auth-gateway (SVL) ] ---> PostgreSQL (pool MAX_DB_CONN)
                     |
                     +--- (BCP, BILLING_TIMEOUT_MS=3000ms) ---> [ billing-core ]
```

## Glossario delle sigle ufficiali

- **`SVL` — Session Validation Layer**  
  Strato logico interno ad `auth-gateway` incaricato della verifica della firma crittografica dei token, del controllo di validità temporale rispetto a `TOKEN_TTL_SECONDS` e del rilevamento di errori come `AUTH_401_EXP`.

- **`BCP` — Billing Core Pipeline**  
  Pipeline di integrazione e verifica tra `auth-gateway` e `billing-core` che instrada le chiamate di controllo stato account/abbonamento, applicando il timeout configurato tramite `BILLING_TIMEOUT_MS` ed esponendo le metriche di latenza `p99_latency_ms`.

- **`ENV_TARGET`**  
  Identificativo standardizzato dell'ambiente di destinazione (`staging` oppure `prod`) utilizzato dalle pipeline di deploy.

## Regole operative e Governance di Produzione (`prod`)

Le seguenti regole hanno valore vincolante per tutto il team SRE e Platform Engineering:

1. **Modifica parametri in produzione (`prod`):**  
   In ambiente **`prod`** è **severamente vietato modificare qualsiasi parametro** di configurazione (inclusi ConfigMap, variabili d'ambiente come `BILLING_TIMEOUT_MS`, `TOKEN_TTL_SECONDS`, `MAX_DB_CONN` o manifest di deployment) direttamente via CLI (`kubectl edit` / `kubectl patch`) o senza revisione.  
   **Regola obbligatoria:** nessuna modifica ai parametri in `prod` può essere applicata senza una **Pull Request (PR) approvata da almeno due maintainer** del repository di configurazione.

2. **Validazione preventiva su `staging`:**  
   Ogni variazione di parametri o aggiornamento di versione (es. migrazione `v2.3` -> `v2.4`) deve essere prima applicata e verificata con successo in ambiente `staging` prima di aprire o fondere la PR verso `prod`.

3. **Allineamento dei runbook:**  
   In seguito all'adozione della `v2.4`, tutte le operazioni sui worker Kubernetes devono passare esclusivamente per `kubectl` e non tramite accessi SSH ai nodi o comandi `systemd`.
