# Runbook Operativo — Disaster Recovery e Business Continuity

Questo runbook definisce le procedure di **Disaster Recovery (DR)** per ripristinare i servizi critici della piattaforma (`auth-gateway`, `auth-worker`, `billing-core` e cluster PostgreSQL HA) in caso di indisponibilità totale della regione primaria.

## Specifiche tecniche e Obiettivi DR

- **RPO (Recovery Point Objective):** **`5 minuti`** (perdita massima di dati tollerata tramite replica asincrona cross-region dei segmenti WAL PostgreSQL).
- **RTO (Recovery Time Objective):** **`20 minuti`** dalla dichiarazione ufficiale dell'incidente Sev-1 al ripristino del traffico di produzione.
- **Regione primaria:** `eu-central-1` (contesto Kubernetes `k8s-prod-eu`).
- **Regione secondaria DR:** **`eu-west-1`** (contesto Kubernetes **`k8s-prod-dr-eu`**), mantenuta in modalità warm-standby con cluster PostgreSQL standby e repliche Kubernetes pronte allo scale-up.
- **Autorizzazione al failover:** il failover di produzione richiede l'autorizzazione congiunta dell'**Incident Commander (IC)** e di almeno **due maintainer** di Platform Engineering.

## Procedure operative

### Fase 1 — Dichiarazione Sev-1 e verifica prerequisiti

1. Dichiarare l'incidente `Sev-1` sul canale di emergenza e verificare che il degrado della regione primaria `eu-central-1` non sia un falso positivo di monitoraggio.
2. Selezionare il contesto Kubernetes di Disaster Recovery:
   ```bash
   export ENV_TARGET=prod
   kubectl config use-context k8s-prod-dr-eu
   ```

### Fase 2 — Promozione del database PostgreSQL standby

1. Verificare lo stato della replica standby nella regione `eu-west-1` e controllare l'ultimo timestamp WAL applicato (entro `RPO = 5 minuti`):
   ```bash
   kubectl exec -n database deploy/patroni-admin -- patronictl -c /etc/patroni/postgres.yml list
   ```
2. Confermare l'isolamento della regione primaria (fencing) per prevenire condizioni di split-brain, quindi promuovere il cluster DR a Primary:
   ```bash
   patronictl -c /etc/patroni/postgres.yml failover --candidate pg-auth-dr-0 --force
   ```

### Fase 3 — Scale-up servizi, Failover DNS e Smoke Test

1. Eseguire lo scale-up dei deployment nel namespace `auth` e `billing` su `k8s-prod-dr-eu`:
   ```bash
   kubectl scale deployment/auth-gateway -n auth --replicas=6
   kubectl scale deployment/auth-worker -n auth --replicas=4
   kubectl scale deployment/billing-core -n billing --replicas=4
   ```
2. Aggiornare il routing DNS weighted spostando il `100%` del traffico verso il bilanciatore di `eu-west-1`.
3. Eseguire i test smoke end-to-end (`authctl status --namespace auth`, `/healthz`, verifica emissione JWT su `/.well-known/jwks.json` e chiamata `BCP`) entro il limite **`RTO = 20 minuti`**.

### Fase 4 — Failback controllato verso la regione primaria

1. Quando `eu-central-1` torna operativa, ricostruire il database primario originale come replica di `eu-west-1` (`patronictl reinit`) finché il lag non scende sotto `10 MB`.
2. Pianificare una finestra di manutenzione con Incident Commander e due maintainer per eseguire uno `switchover` ordinato e riportare gradualmente il traffico DNS su `eu-central-1`.

## Troubleshooting

### `DR_SYNC_FAIL` — Fallimento o blocco della sincronizzazione DR cross-region

- **Causa:** interruzione del tunnel di replica WAL tra `eu-central-1` ed `eu-west-1` o archivi WAL mancanti su object storage cifrato.
- **Soluzione:**
  1. Verificare i log di Patroni e del processo di restore WAL (`pgbackrest` / `wal-g`) sul nodo standby `pg-auth-dr-0`.
  2. Se il gap WAL non è recuperabile in streaming, eseguire un ripristino dall'ultimo snapshot + WAL disponibili su bucket DR e verificare il nuovo RPO effettivo prima di procedere al failover.

### Rischio di Split-Brain durante il failover

- **Causa:** la regione primaria `eu-central-1` torna parzialmente raggiungibile mentre `eu-west-1` è stata promossa a Primary.
- **Soluzione:** applicare immediatamente il fencing di rete e abbassare a `0` i pesi DNS di `eu-central-1`; non rimontare mai il vecchio Primary senza eseguire prima `patronictl reinit`.

## Avvertenze di sicurezza

- **Prevenzione split-brain:** non promuovere mai il database DR senza aver prima verificato l'isolamento dei nodi `eu-central-1` o disabilitato l'ingresso del traffico DNS primario.
- **Integrità dei dati e audit:** tutte le azioni eseguite durante un failover DR devono essere registrate nel log di incidente con timestamp UTC e riferimento al ticket di emergenza.
- **Allineamento segreti KMS/Vault:** verificare periodicamente tramite esercitazioni trimestrali DR che le chiavi KMS per la decifratura WAL e la firma JWT siano replicate e accessibili in `eu-west-1`.
