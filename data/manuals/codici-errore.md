# Catalogo Codici di Errore — `auth-gateway` e Servizi Correlati

Questo catalogo raccoglie i principali codici di errore emessi da `auth-gateway` e dalle componenti integrate (`SVL`, database PostgreSQL e `billing-core`), con relative cause radice e procedure di risoluzione.

## `AUTH_401_EXP` — Token scaduto o disallineamento temporale

- **Componente:** `auth-gateway` / `SVL` (Session Validation Layer)
- **Severità:** Media (HTTP `401 Unauthorized`)
- **Descrizione:** La validazione del token di sessione è fallita perché il timestamp `exp` risulta superato rispetto all'orologio di sistema del nodo.

### Cause principali

1. **Scadenza naturale del token:** il client sta riutilizzando un token oltre il limite configurato da `TOKEN_TTL_SECONDS` (default `900s` nella v2.4).
2. **Deriva dell'orologio (NTP skew):** il nodo applicativo o il server di emissione presenta un **disallineamento NTP superiore a 5 minuti** (`> 300` secondi) rispetto all'ora di riferimento UTC.

### Soluzione e verifiche

1. Controllare lo stato della sincronizzazione oraria tramite **`chrony`** sui nodi interessati:
   ```bash
   chronyc tracking
   chronyc sources -v
   ```
2. Verificare che il campo `System time` in `chronyc tracking` non superi poche decine di millisecondi; se il delta supera 5 minuti, forzare la risincronizzazione e riavviare il demone:
   ```bash
   sudo chronyc makestep
   sudo systemctl restart chronyd
   ```
3. Se gli orologi risultano sincronizzati, verificare che il client esegua correttamente il refresh del token prima della scadenza impostata da `TOKEN_TTL_SECONDS`.

---

## `PG_POOL_09` — Pool connessioni PostgreSQL esaurito

- **Componente:** `auth-gateway` / `auth-worker`
- **Severità:** Alta (HTTP `503 Service Unavailable` o fallimento job)
- **Descrizione:** Il servizio non riesce ad acquisire una connessione libera dal pool verso il database PostgreSQL entro il tempo massimo di attesa.

### Cause principali

1. **Saturazione del parametro `MAX_DB_CONN`:** il numero di connessioni concorrenti richieste supera la capacità allocata per singola istanza o il limite complessivo dell'istanza PostgreSQL.
2. **Transazioni bloccate (`idle in transaction`):** una o più query rimangono aperte in stato `idle in transaction`, trattenendo slot del pool senza rilasciarli.

### Soluzione e verifiche

1. Verificare il valore configurato per **`MAX_DB_CONN`** nelle ConfigMap del namespace `auth` e confrontarlo con il parametro `max_connections` del server PostgreSQL.
2. Ispezionare le sessioni attive su PostgreSQL per individuare query **`idle in transaction`** di lunga durata:
   ```sql
   SELECT pid, usename, state, now() - state_change AS duration, query
   FROM pg_stat_activity
   WHERE state = 'idle in transaction'
   ORDER BY duration DESC;
   ```
3. Terminare eventuali sessioni appese che bloccano il pool (`SELECT pg_terminate_backend(<pid>);`) e verificare nei log applicativi l'eventuale mancata chiusura di transazioni.
4. Se il carico legittimo è aumentato e il database dispone di risorse adeguate, pianificare l'adeguamento di `MAX_DB_CONN` (in `prod` previa PR approvata da almeno due maintainer).

---

## `GW_504_UP` — Timeout upstream verso `billing-core`

- **Componente:** `auth-gateway` / `BCP` (Billing Core Pipeline)
- **Severità:** Critica (HTTP `504 Gateway Timeout`)
- **Descrizione:** La chiamata sincrona da `auth-gateway` verso il servizio upstream `billing-core` non ha ricevuto risposta entro la soglia di timeout configurata.

### Cause principali

1. **Superamento della soglia di timeout predefinita:** `auth-gateway` interrompe la connessione verso `billing-core` dopo **`3000ms`** (3 secondi di default).
2. **Degrado o sovraccarico di `billing-core` / rete interna:** latenza anomala sulla pipeline `BCP` o saturazione delle repliche di `billing-core`.

### Soluzione e verifiche

1. Seguire rigorosamente la sequenza diagnostica descritta in `troubleshooting-rete.md` (nell'ordine: log di `auth-gateway`, metriche `p99_latency_ms`, stato di `billing-core`).
2. Verificare il valore attuale della variabile **`BILLING_TIMEOUT_MS`**, che controlla la soglia di timeout in millisecondi verso `billing-core` (default `3000`).
3. Se il comportamento di `billing-core` è sano ma i payload complessi richiedono temporaneamente più di `3000ms`, è possibile aumentare `BILLING_TIMEOUT_MS` (ad esempio a `5000`). Ricordare che in ambiente `prod` tale modifica richiede una PR approvata da almeno due maintainer.
