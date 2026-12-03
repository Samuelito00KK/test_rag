# Manuale di Deploy — Servizio `auth-gateway`

Questo documento descrive la procedura standard di deploy e aggiornamento del servizio **`auth-gateway`** negli ambienti `staging` e `prod` su cluster Kubernetes.

## Prerequisiti obbligatori

Prima di avviare qualsiasi operazione di deploy, verificare il soddisfacimento di tutti i seguenti requisiti:

- **Versione client CLI**: `KUBECTL_VERSION >= 1.29` (verificabile con `kubectl version --client`).
- **Variabile di ambiente target**: impostare esplicitamente `ENV_TARGET` (`staging` oppure `prod`) nella shell o nella pipeline CI/CD.
- **Accesso al namespace**: permessi RBAC sul namespace `auth`.
- **Connettività PostgreSQL e `billing-core`**: i segreti del database e l'endpoint interno di `billing-core` devono risultare già configurati nei Secret del namespace.

```bash
# Verifica prerequisiti locali prima del deploy
kubectl version --client
export ENV_TARGET=staging
echo "Target selezionato: $ENV_TARGET"
```

## Configurazione variabili principali

Il deployment di `auth-gateway` legge i parametri operativi dalla ConfigMap `auth-gateway-config` nel namespace `auth`:

- `ENV_TARGET`: ambiente di esecuzione (`staging` | `prod`).
- `MAX_DB_CONN`: numero massimo di connessioni nel pool PostgreSQL per singola replica (default consigliato `40` in `staging`, `80` in `prod`).
- `BILLING_TIMEOUT_MS`: timeout in millisecondi per le chiamate verso `billing-core` (default `3000`).

> **Nota operativa per l'ambiente `prod`**: qualsiasi modifica a parametri di configurazione in produzione è soggetta alle regole di governance descritte in `wiki-architettura.md`.

## Procedura di deploy su `staging`

1. Verificare che la variabile `ENV_TARGET` sia valorizzata a `staging`:
   ```bash
   export ENV_TARGET=staging
   kubectl config use-context k8s-staging-eu
   ```
2. Applicare i manifest aggiornati della release e attendere il rollout completo:
   ```bash
   kubectl apply -k deploy/overlays/${ENV_TARGET} -n auth
   kubectl rollout status deployment/auth-gateway -n auth --timeout=180s
   ```
3. Controllare che tutti i pod risultino in stato `Ready` e rispondano sull'endpoint `/healthz`:
   ```bash
   kubectl get pods -n auth -l app=auth-gateway
   kubectl exec -n auth deploy/auth-gateway -- curl -fsS http://localhost:8080/healthz
   ```

## Procedura di deploy su `prod`

1. Confermare l'esito positivo dei test smoke su `staging` e verificare l'approvazione della Pull Request di rilascio.
2. Impostare `ENV_TARGET=prod` e selezionare il contesto di produzione:
   ```bash
   export ENV_TARGET=prod
   kubectl config use-context k8s-prod-eu
   ```
3. Eseguire il rollout progressivo (`RollingUpdate`) e monitorare i log per almeno 5 minuti:
   ```bash
   kubectl apply -k deploy/overlays/${ENV_TARGET} -n auth
   kubectl rollout status deployment/auth-gateway -n auth --timeout=300s
   kubectl logs -n auth deployment/auth-gateway --tail=100 -f
   ```

## Nota operativa versione precedente (v2.3) — Riavvio worker

Nella procedura legacy della **versione v2.3**, i processi `auth-worker` venivano eseguiti come servizi systemd dedicati sulle VM applicative. In caso di aggiornamento configurazione nella v2.3, il riavvio dei worker veniva eseguito manualmente con:

```bash
# Procedura valida solo per la versione v2.3 (vedi release-notes-v2.4.md per v2.4)
sudo systemctl restart auth-worker
sudo systemctl status auth-worker --no-pager
```

## Rollback rapido

In caso di anomalie critiche dopo il deploy, eseguire il rollback alla revisione precedente del deployment:

```bash
kubectl rollout undo deployment/auth-gateway -n auth
kubectl rollout status deployment/auth-gateway -n auth --timeout=180s
```
