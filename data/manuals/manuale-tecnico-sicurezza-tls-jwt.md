# Manuale Tecnico — Sicurezza Trasporto mTLS e Gestione Token JWT

Questo manuale definisce gli standard crittografici, il ciclo di vita delle chiavi di firma JWT (`SVL`) e la configurazione **mTLS (Mutual TLS)** interna tra `auth-gateway`, `auth-worker` e `billing-core` sulla pipeline `BCP`.

## Specifiche tecniche

- **Algoritmi di firma JWT ammessi:** **`RS256`** (RSA 2048/4096 bit) ed **`EdDSA`** (Ed25519). Qualsiasi altro algoritmo (inclusi `HS256` o `none`) viene rifiutato dal `SVL`.
- **Endpoint pubblico chiavi di verifica:** `/.well-known/jwks.json` esposto da `auth-gateway`.
- **Rotazione programmata chiavi JWKS:** ogni **`30 giorni`** con generazione anticipata della nuova chiave identificata da `kid`.
- **Finestra di grazia (`JWKS_GRACE_HOURS`):** **`48` ore** durante le quali sia la chiave precedente che la nuova chiave restano pubblicate in `/.well-known/jwks.json` per evitare interruzioni ai token ancora validi entro `TOKEN_TTL_SECONDS`.
- **mTLS interno (`auth-gateway` <-> `billing-core`):** certificati X.509 emessi automaticamente da **`cert-manager`** con durata breve di **`24 ore`**, rotazione automatica a `16` ore e identità **SPIFFE ID** (`spiffe://cluster.local/ns/<namespace>/sa/<service-account>`).

## Procedure operative

### Verifica dello stato JWKS e dei certificati mTLS

1. Controllare i `kid` attualmente attivi pubblicati sull'endpoint JWKS:
   ```bash
   curl -fsS https://auth.internal.corp/.well-known/jwks.json | jq '.keys[] | {kid, alg, use}'
   ```
2. Verificare lo stato e la scadenza dei certificati mTLS gestiti da `cert-manager` nei namespace `auth` e `billing`:
   ```bash
   kubectl get certificates -n auth
   kubectl get certificates -n billing
   ```

### Rotazione d'emergenza delle chiavi di firma JWT

In caso di sospetta compromissione di una chiave privata di firma:

1. Avviare la rotazione immediata tramite `authctl` specificando il ticket di sicurezza/incidente (in `prod` richiede approvazione secondo le regole di governance):
   ```bash
   authctl keys rotate --emergency --profile prod --change-ticket SEC-901
   ```
2. Verificare che il nuovo `kid` risulti esposto su `/.well-known/jwks.json` e che la chiave compromessa sia stata rimossa immediatamente dall'elenco pubblico (azzerando la finestra `JWKS_GRACE_HOURS` in modalità `--emergency`).
3. Monitorare i log di `auth-gateway` per confermare l'emissione di nuovi token con il nuovo `kid`.

## Troubleshooting

### `JWT_401_KID` — `kid` del token non trovato in JWKS

- **Causa:** il client sta inviando un token firmato con una chiave ruotata oltre la finestra **`JWKS_GRACE_HOURS=48`**, oppure una replica di `auth-gateway` ha una cache JWKS locale obsoleta.
- **Soluzione:**
  1. Verificare i `kid` presenti su `/.well-known/jwks.json`.
  2. Se il `kid` è recente ma rifiutato da un solo pod, eseguire `kubectl rollout restart deployment/auth-gateway -n auth` (o verificare l'allineamento orario come per `AUTH_401_EXP`).

### `SEC_495_MTLS` — Handshake mTLS fallito tra `auth-gateway` e `billing-core`

- **Causa:** certificato client scaduto oltre le **`24 ore`** per blocco di `cert-manager`, oppure mismatch dell'identità **SPIFFE ID** nelle policy di autorizzazione di `billing-core`.
- **Soluzione:**
  1. Ispezionare lo stato `Ready` dei certificati con `kubectl describe certificate -n auth` e verificare i log di `cert-manager`.
  2. Verificare che il ServiceAccount del pod chiamante corrisponda allo SPIFFE ID autorizzato su `billing-core` prima di riavviare i pod.

## Avvertenze di sicurezza

- **Divieto assoluto di `alg=none`:** il parser JWT del `SVL` rifiuta categoricamente token con header `alg: none` o algoritmi simmetrici non autorizzati.
- **Custodia chiavi private in KMS/HSM:** le chiavi private di firma JWT non devono mai essere esportate su filesystem locale o ConfigMap; devono risiedere esclusivamente in **KMS/HSM**.
- **Validazione rigorosa delle identità mTLS:** è vietato disabilitare la verifica del certificato peer o dello SPIFFE ID sui canali interni della pipeline `BCP`, anche in `staging`.
