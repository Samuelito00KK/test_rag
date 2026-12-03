# Manuale Utente — CLI Operativa `authctl`

La CLI **`authctl`** è lo strumento ufficiale da riga di comando per interagire con la piattaforma `auth-gateway` e `auth-worker`, ispezionare i token di sessione `SVL`, verificare lo stato dei deployment Kubernetes e gestire i profili operativi in `staging` e `prod`.

## Specifiche tecniche e Configurazione

- **Versione minima supportata:** **`authctl >= 2.4.0`** (allineata alla piattaforma Auth v2.4).
- **Percorso file di configurazione:** `~/.config/authctl/config.yaml` (su Linux/macOS) oppure `%APPDATA%\authctl\config.yaml` (su Windows).
- **Permessi obbligatori del file di configurazione:** **`0600`** (`rw-------`); la CLI rifiuta l'avvio se il file è leggibile da altri utenti o gruppi.
- **Durata del refresh token OIDC locale:** **`8 ore`**, al termine delle quali è necessario ripetere `authctl login`.
- **Governance ambiente `prod`:** qualsiasi comando di modifica o rotazione in produzione richiede obbligatoriamente il flag **`--change-ticket <ID>`** (collegato a una PR approvata da almeno due maintainer).

Esempio di struttura minima di `~/.config/authctl/config.yaml`:

```yaml
current_profile: staging
profiles:
  staging:
    gateway_url: https://auth.staging.internal.corp
    namespace: auth
    kube_context: k8s-staging-eu
  prod:
    gateway_url: https://auth.internal.corp
    namespace: auth
    kube_context: k8s-prod-eu
```

## Procedure operative

### Autenticazione OIDC e verifica stato piattaforma

1. Impostare i permessi sicuri sul file di configurazione:
   ```bash
   chmod 600 ~/.config/authctl/config.yaml
   ```
2. Eseguire il login OIDC (apre il flusso browser con verifica MFA del portale IAM):
   ```bash
   authctl login --profile staging
   ```
3. Verificare la versione installata e lo stato dei componenti Kubernetes nel namespace `auth`:
   ```bash
   authctl version
   authctl status --namespace auth
   ```

### Ispezione token e confronto configurazioni

1. Per verificare i claim (`sub`, `exp`, `kid`) di un token JWT rispetto a `TOKEN_TTL_SECONDS`:
   ```bash
   authctl token inspect --verify-jwks
   ```
2. Per confrontare le ConfigMap attive tra `staging` e `prod` senza applicare modifiche:
   ```bash
   authctl config diff --from staging --to prod
   ```
3. Per eseguire un'operazione operativa approvata in ambiente `prod` (es. rotazione o drain):
   ```bash
   authctl rollout check --profile prod --change-ticket CHG-2048
   ```

## Troubleshooting

### `CLI_401_PROFILE` — Sessione locale assente o refresh token scaduto

- **Causa:** il refresh token OIDC locale ha superato la durata massima di **`8 ore`**, il profilo selezionato non esiste in `config.yaml` oppure i permessi del file non sono `0600`.
- **Soluzione:**
  1. Controllare i permessi con `ls -l ~/.config/authctl/config.yaml` e correggerli con `chmod 600`.
  2. Verificare il profilo attivo con `authctl profile list` ed eseguire nuovamente `authctl login --profile <nome>`.

### `CLI_502_PROXY` — Errore di connessione attraverso proxy aziendale

- **Causa:** la variabile d'ambiente `HTTPS_PROXY` intercetta il traffico verso gli endpoint interni `.internal.corp` oppure manca l'esclusione in `NO_PROXY`.
- **Soluzione:**
  1. Verificare che `NO_PROXY` includa `.internal.corp,localhost,127.0.0.1`:
     ```bash
     export NO_PROXY=".internal.corp,localhost,127.0.0.1"
     ```
  2. Ritentare `authctl status --namespace auth` e verificare la raggiungibilità TLS della VPN.

## Avvertenze di sicurezza

- **Protezione credenziali locali:** non copiare il file `config.yaml` o la cache token `~/.config/authctl/tokens.json` in container, repository o directory condivise.
- **Controllo ambiente attivo:** prima di lanciare qualsiasi comando, confermare sempre il profilo corrente (`authctl profile current`) per evitare operazioni accidentali su `prod`.
- **Divieto di bypass su `prod`:** in ambiente di produzione l'uso del flag `--change-ticket` è obbligatorio e tracciato nei log di audit; l'uso diretto di `kubectl edit` resta vietato dalle policy di governance.
