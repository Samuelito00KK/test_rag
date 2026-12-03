# Manuale Tecnico — Cluster PostgreSQL HA, Patroni e PgBouncer

Questo documento descrive l'architettura ad alta disponibilità (HA) del database **PostgreSQL 16.4** utilizzato da `auth-gateway`, `auth-worker` e `billing-core`, inclusa la gestione del connection pooling con **PgBouncer**, il monitoraggio della replica e le procedure operative di failover controllato.

## Specifiche tecniche

- **Motore database:** **PostgreSQL 16.4** gestito tramite orchestratore **Patroni** in topologia **1 Primary + 2 Replicas** sincrone/asincrone su zone di disponibilità distinte (`az-a`, `az-b`, `az-c`).
- **Connection Pooler:** **PgBouncer** configurato in modalità **`transaction pooling`** davanti al cluster Patroni.
- **Parametri chiave del pool e query:**
  - **`PGBOUNCER_DEFAULT_POOL_SIZE`:** `60` connessioni lato server per database/utente applicativo.
  - **`MAX_DB_CONN`:** limite di pool applicativo configurato nelle ConfigMap di `auth-gateway` (`40` in `staging`, `80` in `prod`) verso PgBouncer.
  - **`STATEMENT_TIMEOUT_MS`:** `8000` ms (8 secondi) per interrompere automaticamente query anomale prima che saturino il pool.
- **Soglia massima Replication Lag tollerata:** **`10 MB`** (o `< 5` secondi) tra Primary e Replicas.
- **Backup e Archiviazione WAL:** snapshot giornalieri + streaming continuo dei segmenti WAL su object storage cifrato con **AES-256** e retention di `35` giorni.

## Procedure operative

### Verifica stato del cluster Patroni e PgBouncer

1. Controllare ruolo corrente, stato della replica e lag sui nodi del cluster `pg-auth-cluster`:
   ```bash
   kubectl exec -n database deploy/patroni-admin -- patronictl -c /etc/patroni/postgres.yml list
   ```
2. Verificare i pool attivi, le connessioni in attesa (`cl_waiting`) e i server attivi su PgBouncer:
   ```sql
   SHOW POOLS;
   SHOW STATS;
   ```

### Switchover controllato (manutenzione pianificata)

1. Verificare che tutte le repliche siano in stato `running` e con replication lag inferiore a **`10 MB`**.
2. Eseguire lo switchover controllato verso una replica sana (in `prod` solo previa finestra approvata e PR):
   ```bash
   patronictl -c /etc/patroni/postgres.yml switchover --master pg-auth-0 --candidate pg-auth-1
   ```
3. Confermare che `auth-gateway` e `auth-worker` abbiano ristabilito le connessioni tramite PgBouncer senza incrementi di errori `PG_POOL_09`.

## Troubleshooting

### `PG_REPL_LAG` — Ritardo di replica superiore a `10 MB`

- **Causa:** picco di scritture batch da `auth-worker`, banda di rete satura tra zone di disponibilità oppure checkpoint I/O lenti sulla replica.
- **Soluzione:**
  1. Verificare `Lag in MB` tramite `patronictl list` e controllare i grafici IOPS/disco del nodo replica interessato.
  2. Ridurre temporaneamente la concorrenza dei job di pulizia di `auth-worker` e verificare eventuali query lunghe che trattengono il vacuum.

### `PG_LOCK_WAIT` — Contesa di lock e correlazione con `PG_POOL_09`

- **Causa:** transazioni lunghe o `idle in transaction` bloccano righe critiche, accumulando richieste in attesa su PgBouncer fino a esaurire `PGBOUNCER_DEFAULT_POOL_SIZE=60` e generare errori **`PG_POOL_09`** lato `auth-gateway`.
- **Soluzione:**
  1. Individuare i lock bloccanti e le sessioni `idle in transaction` sul Primary:
     ```sql
     SELECT pid, usename, state, wait_event_type, wait_event, now() - query_start AS elapsed, query
     FROM pg_stat_activity
     WHERE state <> 'idle'
     ORDER BY elapsed DESC;
     ```
  2. Verificare che `STATEMENT_TIMEOUT_MS=8000` sia attivo sul ruolo applicativo e terminare i backend bloccati con `SELECT pg_terminate_backend(<pid>);`.

## Avvertenze di sicurezza

- **Trasporto cifrato obbligatorio:** tutte le connessioni verso PgBouncer e PostgreSQL devono utilizzare **TLS 1.3** con verifica del certificato **`sslmode=verify-full`**.
- **Rotazione credenziali database:** le password e i certificati client dei ruoli applicativi vengono ruotati automaticamente tramite **Vault ogni `60` giorni**; è vietato creare utenti statici con privilegi `SUPERUSER` per i microservizi.
- **Protezione dei backup:** gli archivi WAL e gli snapshot cifrati AES-256 sono accessibili solo dal ruolo di servizio backup con chiavi gestite in KMS.
