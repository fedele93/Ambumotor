# Guida al Deploy — Oracle Cloud EU + Dominio Infomaniak + Backup Server di Casa

Guida pratica passo-passo per pubblicare **Ambumotoneurone Web App** sull'architettura scelta:
- **Server applicativo**: Oracle Cloud Always Free (regione **Italy Northwest – Milano** o **Germany Central – Francoforte**, VM **ARM64 Ampere A1** con Ubuntu 24.04)
- **Dominio & DNS**: **Infomaniak** (sottodominio dedicato, es. `ambu.tuodominio.it`)
- **HTTPS**: certificato Let's Encrypt automatico con **Caddy** dentro Docker
- **Backup off-site & riserva**: **Server di casa** (copia notturna automatica di `dati_server/`)

> [!NOTE]
> Sia `python:3.13-slim` sia `caddy:2-alpine` nel nostro [Dockerfile](file:///c:/Users/Fedel/Desktop/Ambumotoneurone/Dockerfile) e [docker-compose.yml](file:///c:/Users/Fedel/Desktop/Ambumotoneurone/docker-compose.yml) sono **nativamente multi-architettura (ARM64 + x86_64)**: funzionano identici su Oracle Ampere A1, su Infomaniak e sul server di casa.

---

## 1. Preparazione VM su Oracle Cloud (EU)

1. Crea l'account scegliendo come **Home Region** `Italy Northwest (Milan)` o `Germany Central (Frankfurt)` *(non modificabile in seguito)*.
2. *(Consigliato)* Passa al profilo **Pay-As-You-Go** rimanendo dentro le risorse **Always Free** (VM `VM.Standard.A1.Flex`, es. 2 OCPU / 12 GB RAM, boot volume 50–100 GB) e imposta un **Budget Alert a €1** così eviti stop per inattività e "Out of capacity" restando a €0/mese.
3. Assegna un **IP Pubblico Riservato (Reserved Public IP)** alla VM, così l'IP non cambia mai al riavvio.
4. **Apri le porte 80 e 443 in DUE posti (passaggio fondamentale su Oracle Cloud!)**:
   - **Nel pannello Oracle Cloud**: *Networking → Virtual Cloud Networks → tua VCN → Security Lists → Default Security List → Add Ingress Rules*:
     - Source CIDR `0.0.0.0/0`, Protocol `TCP`, Destination Port `80`
     - Source CIDR `0.0.0.0/0`, Protocol `TCP`, Destination Port `443`
   - **Dentro Ubuntu sulla VM Oracle** (le immagini Ubuntu di Oracle bloccano di default 80/443 in `iptables`):
     ```bash
     sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
     sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
     sudo netfilter-persistent save
     ```
5. **Installa Docker e Docker Compose sulla VM**:
   ```bash
   curl -fsSL https://get.docker.com | sudo sh
   sudo usermod -aG docker $USER
   # Esci e rientra in SSH per applicare il gruppo docker
   ```

---

## 2. Configurazione DNS su Infomaniak

Nel pannello **Infomaniak → Domini → tuodominio.it → Zona DNS**:
1. Aggiungi un record di tipo **`A`**:
   - **Sorgente / Host**: `ambu` *(per ottenere `ambu.tuodominio.it`)*
   - **Target / IP**: l'IP pubblico riservato della VM Oracle
   - **TTL**: `300` (5 minuti)
2. Attendi 2–5 minuti e verifica da PC che `ambu.tuodominio.it` risolva all'IP Oracle (`nslookup ambu.tuodominio.it`).

---

## 3. Deploy della Web App su Oracle Cloud

Copia la cartella del progetto sulla VM Oracle (es. in `/opt/ambumotoneurone` tramite `scp`/`rsync` o Git), poi:

```bash
cd /opt/ambumotoneurone

# 1. Configura le variabili d'ambiente
cp .env.example .env
python3 -c "import secrets; print(secrets.token_hex(32))"
# Incolla la chiave generata in AMBU_SECRET_KEY dentro .env
nano .env

# 2. Configura il dominio per HTTPS automatico
cp Caddyfile.example Caddyfile
nano Caddyfile   # sostituisci ambu.tuodominio.it con il tuo sottodominio Infomaniak

# 3. Prepara la cartella persistente dei dati (se migri i DB esistenti dal PC, copiali qui!)
mkdir -p dati_server
# (opzionale) copia anagrafica.db, clinica.db, allegati_pdf/, template_lettere/ in dati_server/

# 4. Avvia Web App + Caddy HTTPS
docker compose up -d --build

# 5. Verifica che tutto sia attivo (HTTPS viene emesso da Caddy in ~10 secondi)
docker compose logs -f
```

---

## 4. Primo accesso, sicurezza e PWA sul PC

1. Apri `https://ambu.tuodominio.it` da Chrome o Edge.
2. Completa la schermata **Configurazione iniziale** creando il primo account **Admin** (password min. 10 caratteri).
3. Entra in **Impostazioni → Sicurezza & 2FA** e attiva la **2FA con Google/Microsoft Authenticator** (fortemente consigliata per l'account Admin su server pubblico).
4. Entra in **Impostazioni → Utenti & Audit** per creare gli account dei colleghi (`Medico` o `Admin`).
5. **Installazione sul PC (PWA)**: clicca sull'icona *"Installa Ambumotoneurone"* nella barra indirizzi di Edge/Chrome per avere l'icona sul Desktop e la finestra dedicata.

---

## 5. Backup notturno automatico verso il Server di Casa (e piano di riserva)

L'app salva già ogni 24 ore copie consistenti a caldo in `dati_server/backup/` (`sqlite3.backup()`). Per portarle automaticamente sul tuo **server di casa** ogni notte:

### Opzione semplice (`rsync` via SSH con chiave dedicata)
Sul **server di casa**, crea una cartella `/backup/ambumotoneurone` e aggiungi un cron notturno (`crontab -e`):

```cron
# Ogni notte alle 03:30 sincronizza backup DB, allegati PDF e template Word da Oracle a casa
30 3 * * * rsync -az --delete -e "ssh -i /home/utente/.ssh/id_oracle_backup" ubuntu@IP_ORACLE:/opt/ambumotoneurone/dati_server/backup/ /backup/ambumotoneurone/backup/ && rsync -az -e "ssh -i /home/utente/.ssh/id_oracle_backup" ubuntu@IP_ORACLE:/opt/ambumotoneurone/dati_server/allegati_pdf/ /backup/ambumotoneurone/allegati_pdf/ && rsync -az -e "ssh -i /home/utente/.ssh/id_oracle_backup" ubuntu@IP_ORACLE:/opt/ambumotoneurone/dati_server/template_lettere/ /backup/ambumotoneurone/template_lettere/
```

*(In alternativa, puoi usare **`restic`** verso il server di casa o uno storage EU cifrato per avere backup deduplicati e cifrati end-to-end).*

### Ripristino / Migrazione in 5 minuti (su server di casa o Infomaniak)
Se Oracle avesse un problema o volessi spostare tutto su un altro server:
1. Copia la cartella del progetto sul nuovo server (o sul server di casa).
2. Metti dentro `dati_server/` gli ultimi file di backup rinominati in `anagrafica.db`, `clinica.db`, `utenti.db` insieme a `allegati_pdf/` e `template_lettere/`.
3. Lancia `docker compose up -d --build`.
4. Su Infomaniak aggiorna l'IP del record DNS `A` di `ambu.tuodominio.it` — in 5 minuti sei di nuovo online senza aver perso un solo dato.

---

## 6. Note GDPR & Privacy
Prima di inserire dati reali di pazienti online:
- Verifica il **DPA (Data Processing Agreement)** di Oracle Cloud per la regione UE scelta.
- Abilita la cifratura del volume di boot/dati su Oracle Cloud (attiva di default sui volumi Oracle) e mantieni cifrato il disco di backup sul server di casa.
- Usa sempre account personali (mai credenziali condivise tra medici) e attiva la **2FA** sugli account `Admin`.

---

## 7. Test locale sul PC Windows (prima del deploy)

```powershell
.\venv\Scripts\python.exe server.py
```
Poi apri `http://127.0.0.1:5000` nel browser del PC.
