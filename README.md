# Tombola Napoletana — Webapp

Applicazione web per giocare alla **Tombola Italiana (1–90)** in tempo reale con due modalità di accesso distinte:

1. **Tabellone & Premi (Banditore)** — al massimo **1 solo tabellone attivo** alla volta.
2. **Giocatore (Cartella)** — ogni utente può acquistare al massimo **1 cartella** (architettura già predisposta per estendere in futuro a più cartelle modificando `MAX_CARDS_PER_PLAYER` in `game.py`).

## Funzionalità principali

- **Un solo Tabellone attivo**: il server applica un lock esclusivo con heartbeat automatico e rilascio immediato alla chiusura della scheda o tramite pulsante *Rilascia Tabellone*.
- **Animazione di estrazione + Velocità selezionabile**:
  - Panariello animato su Canvas con palline in movimento, suspense sui numeri e rivelazione con la **Smorfia Napoletana (1–90)**.
  - 4 preset di velocità (**Lenta**, **Normale**, **Veloce**, **Istantanea**) + cursori dedicati per durata animazione e intervallo di **Auto-Estrazione**.
  - Effetti sonori sintetizzati (Web Audio API) e opzionale lettura vocale in italiano.
- **Premi automatici in tempo reale**: Ambo, Terno, Quaterna, Cinquina e Tombola con calcolo automatico del montepremi, notifica celebrativa e coriandoli sincronizzati su Tabellone e Giocatori.
- **Vista dall'alto del Tabellone per ogni client**: ogni giocatore vede sempre in diretta la panoramica dall'alto dei 90 numeri (con i 6 cartelloni classici), l'ultimo numero estratto e l'evidenziazione dei numeri presenti sulla propria cartella.
- **Timer sincronizzato per la prossima estrazione**: sia sul Tabellone che su ogni client giocatore è visibile un conto alla rovescia sincronizzato dal server che mostra quando verrà estratto il prossimo numero durante l'Auto-Estrazione.
- **Cartelle autentiche 3×9**: 15 numeri (5 per riga, colonne ordinate per decina 1–9 ... 80–90), anteprima con cambio rapido prima dell'acquisto, modalità segnalini manuali o evidenziazione automatica.
- **Zero dipendenze esterne**: usa solo Python 3 standard library + HTML5/CSS3/JS.

## Avvio rapido

```bash
python3 server.py
```

Di default la webapp è disponibile su:
- Locale: `http://localhost:8000`
- Rete locale (altri smartphone/PC sulla stessa Wi-Fi): `http://<tuo-ip-lan>:8000`

Puoi scegliere una porta diversa con:

```bash
python3 server.py --port 8080
```

> **Suggerimento per provare da solo su un unico PC:** apri una scheda del browser come **Tabellone** e altre schede come **Giocatori**. Le sessioni sono isolate per scheda (`sessionStorage`), così puoi anche verificare che aprendo un'ulteriore scheda non è possibile attivare un secondo Tabellone mentre il primo è attivo!

## Test automatici

```bash
python3 -m unittest discover -s tests -v
```

## Pubblicazione online su Render tramite GitHub Actions

Il progetto include già tutto l'occorrente per la pubblicazione automatica su **Render (piano gratuito)**:
- `Dockerfile` (Python 3.13 slim, utente non-root, nessuna dipendenza esterna)
- `render.yaml` (Blueprint Render con `healthCheckPath: /healthz`, 1 istanza per lo stato multiplayer condiviso e `autoDeploy: false` delegato a GitHub Actions)
- `.github/workflows/ci-deploy.yml` (esegue i test Python, verifica il build Docker e lancia il deploy su Render ad ogni push su `main`)

### Passaggi per pubblicare

1. **Carica il progetto su GitHub** (branch `main`):
   ```bash
   git init
   git branch -M main
   git add .
   git commit -m "Tombola webapp con CI/CD Render"
   git remote add origin https://github.com/<tuo-utente>/<tuo-repo>.git
   git push -u origin main
   ```
2. **Crea il servizio su Render**:
   - Accedi a [render.com](https://render.com) (anche con account GitHub).
   - Vai su **New + → Blueprint**, seleziona il tuo repository GitHub e conferma: Render leggerà `render.yaml` e creerà automaticamente il Web Service gratuito `tombola-webapp`.
3. **Collega GitHub Actions al Deploy Hook di Render**:
   - Su Render apri il servizio `tombola-webapp` → **Settings** → **Deploy Hook** e copia l'URL del webhook.
   - Su GitHub apri il repository → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**:
     - **Name:** `RENDER_DEPLOY_HOOK_URL`
     - **Secret:** incolla l'URL del Deploy Hook di Render.
4. **Deploy automatico**:
   - Da questo momento ogni `push` su `main` (o avvio manuale da **Actions → CI & Deploy su Render → Run workflow**) eseguirà automaticamente i test, costruirà l'immagine Docker per verifica e pubblicherà la nuova versione su Render solo se tutto è verde.

> **Nota sul piano gratuito di Render:** dopo circa 15 minuti senza traffico il servizio va in standby e al primo accesso impiega qualche decina di secondi a riattivarsi (azzerando la partita in memoria). Per giocare in compagnia basta aprire l'URL `.onrender.com` un minuto prima di iniziare!

