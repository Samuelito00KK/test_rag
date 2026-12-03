# Manuale Utente — Portale Self-Service IAM (`iam.internal.corp`)

Questo manuale descrive l'utilizzo del **Portale Self-Service IAM** (`https://iam.internal.corp`) per la gestione delle identità operative, l'attivazione dell'autenticazione multi-fattore (MFA), la creazione di token API applicativi e le procedure di revoca d'emergenza delle sessioni gestite dal `SVL` (Session Validation Layer).

## Specifiche tecniche e Requisiti di accesso

- **Endpoint portale:** `https://iam.internal.corp` (accessibile esclusivamente tramite VPN aziendale o bastion Zero-Trust).
- **Metodi MFA supportati:** TOTP (RFC 6238, codice a 6 cifre ogni 30 secondi) e hardware key FIDO2/WebAuthn.
- **Scadenza massima API Token (`API_KEY_MAX_DAYS`):** `90` giorni (valore massimo non estendibile per token applicativi di servizio).
- **Scadenza sessione web portale:** `8` ore (allineata al refresh token OIDC), con timeout per inattività di `30` minuti.
- **Soglia blocco automatico (`IAM_LOCKOUT_THRESHOLD`):** `5` tentativi MFA falliti consecutivi comportano il blocco temporaneo dell'account per **`15 minuti`**.

## Procedure operative

### Attivazione e verifica MFA (TOTP / FIDO2)

1. Accedere a `https://iam.internal.corp` con le credenziali SSO aziendali.
2. Aprire la sezione **Profilo > Sicurezza e MFA** e selezionare **Aggiungi metodo**.
3. Per configurare **TOTP**, scansionare il QR code con l'app authenticator approvata e inserire due codici consecutivi per confermare la sincronizzazione oraria.
4. Per configurare una **chiave FIDO2**, collegare il dispositivo hardware USB-C/NFC e completare la registrazione toccando il sensore.
5. Scaricare i `6` codici di backup monouso e conservarli esclusivamente nel password manager aziendale.

### Generazione di un API Token applicativo

1. Selezionare **Token Applicativi > Nuovo Token**, specificando un nome descrittivo, l'ambiente (`staging` o `prod`) e gli scope minimi richiesti (`read:auth`, `write:billing-meta`).
2. Impostare la durata desiderata entro il limite massimo consentito da **`API_KEY_MAX_DAYS=90`**.
3. Confermare la creazione tramite sfida MFA attiva. Il segreto del token viene mostrato una sola volta al momento della creazione.

### Assegnazione ruoli RBAC e revoca emergenza sessioni

1. Per richiedere o assegnare un ruolo RBAC su un namespace Kubernetes (`auth` o `billing`), aprire **Accessi RBAC > Richiedi Ruolo**. Le assegnazioni verso l'ambiente `prod` richiedono l'approvazione di almeno un maintainer del team Platform Engineering.
2. In caso di sospetta compromissione di un account o token, accedere a **Sessioni Attive > Revoca Tutte le Sessioni**. L'operazione invia un segnale di invalidazione immediata verso `auth-gateway` e il **Session Validation Layer (`SVL`)**, terminando tutti i token attivi prima della scadenza di `TOKEN_TTL_SECONDS`.

## Troubleshooting

### `IAM_403_MFA` — Accesso negato per MFA mancante o desincronizzato

- **Causa:** l'utente tenta di accedere a un ruolo privilegiato o generare un token senza una sfida MFA valida negli ultimi `15` minuti, oppure l'orologio del dispositivo TOTP è disallineato.
- **Soluzione:**
  1. Verificare che data e ora dello smartphone siano impostate su sincronizzazione automatica di rete.
  2. Eseguire logout e nuovo login SSO su `iam.internal.corp` completando la verifica MFA.
  3. Se il problema persiste, aprire un ticket al Service Desk IT per eseguire il re-enrollment del token TOTP.

### `IAM_429_LOCK` — Account temporaneamente bloccato

- **Causa:** superamento della soglia di `5` tentativi MFA o password errati consecutivi (`IAM_LOCKOUT_THRESHOLD`).
- **Soluzione:**
  1. Attendere **`15 minuti`** per lo sblocco automatico oppure contattare un amministratore IAM per lo sblocco anticipato previa verifica identità.
  2. Dopo lo sblocco, verificare l'assenza di client o script automatici che utilizzano credenziali scadute causando nuovi tentativi falliti.

## Avvertenze di sicurezza

- **Divieto di condivisione:** i token personali e i codici TOTP sono strettamente individuali; è vietato condividerli tra membri del team o inserirli in repository Git.
- **Principio del privilegio minimo:** assegnare ai token applicativi esclusivamente gli scope necessari e ruotarli prima della scadenza di **`API_KEY_MAX_DAYS=90`**.
- **Segnalazione incidenti:** in caso di perdita della chiave FIDO2 o sospetta esposizione di un API token, eseguire immediatamente la revoca delle sessioni verso `SVL` e notificare il team Security Operations.
