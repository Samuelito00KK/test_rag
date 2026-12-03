# Guida Diagnostica — Latenza Elevata ed Errori 504

Questa guida definisce il flusso operativo standard da seguire quando gli alert segnalano latenza elevata o errori HTTP `504` (in particolare il codice **`GW_504_UP`**) provenienti da `auth-gateway`.

## Ordine di verifica obbligatorio

Per isolare rapidamente se il problema risiede nel gateway, nella rete interna o nel servizio upstream, le verifiche vanno eseguite **rigorosamente in questo ordine**:

1. **Log di `auth-gateway`**
2. **Metriche `p99_latency_ms`**
3. **Stato di `billing-core`**

---

## Step 1 — Verifica dei log di `auth-gateway`

Controllare immediatamente i log recenti di `auth-gateway` nel namespace `auth` per confermare la presenza di errori `GW_504_UP`, `PG_POOL_09` o warning di timeout verso `billing-core`.

```bash
kubectl logs -n auth deployment/auth-gateway --since=15m | grep -E "GW_504_UP|PG_POOL_09|timeout"
```

Cosa osservare nei log:
- Presenza ricorrente di `"error_code": "GW_504_UP"` indica il superamento della soglia `BILLING_TIMEOUT_MS` (default `3000ms`) verso `billing-core`.
- Presenza contestuale di `"error_code": "PG_POOL_09"` suggerisce un blocco secondario sul pool PostgreSQL (`MAX_DB_CONN` o query `idle in transaction`).

---

## Step 2 — Analisi delle metriche `p99_latency_ms`

Dopo aver ispezionato i log, analizzare l'andamento della metrica **`p99_latency_ms`** sulla dashboard di osservabilità (o tramite query PromQL) per valutare l'ampiezza del degrado:

```promql
histogram_quantile(0.99, sum(rate(auth_gateway_bcp_request_duration_ms_bucket[5m])) by (le))
```

Interpretazione:
- Se `p99_latency_ms` supera stabilmente `2500ms` avvicinandosi a `3000ms`, i timeout `GW_504_UP` stanno impattando la coda delle richieste lungo la `BCP` (Billing Core Pipeline).
- Confrontare `p99_latency_ms` in `prod` con l'andamento delle chiamate in ingresso per escludere un picco anomalo di traffico rispetto a un rallentamento upstream.

---

## Step 3 — Controllo dello stato di `billing-core`

Solo dopo aver verificato i log di `auth-gateway` e le metriche `p99_latency_ms`, verificare lo stato operativo di **`billing-core`** (pod, risorse CPU/memoria, endpoint di salute e log upstream):

```bash
kubectl get pods -n billing -l app=billing-core
kubectl top pods -n billing -l app=billing-core
kubectl logs -n billing deployment/billing-core --since=15m --tail=100
```

Azioni correttive consigliate:
- Se i pod di `billing-core` risultano in `CrashLoopBackOff`, `OOMKilled` o saturi di CPU, scalare o riavviare le repliche di `billing-core` prima di modificare qualsiasi timeout.
- Se `billing-core` è sano ma i tempi fisiologici della pipeline `BCP` eccedono `3000ms`, valutare l'adeguamento del parametro `BILLING_TIMEOUT_MS` (ricordando che in `prod` è necessaria una PR approvata da almeno due maintainer come da `wiki-architettura.md`).
