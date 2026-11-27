# TODO — Ambumotoneurone

Roadmap per passare dal prototipo attuale a un progetto usabile davvero.
Le voci sono in ordine consigliato: ogni fase costruisce sulla precedente.

## Fase 0 — Base (fatta ✅)

- [x] Ambiente Python portabile + venv + Flask + pywebview
- [x] Database SQLite locale con tabella `pazienti` (ID = UUID4)
- [x] Ricerca per nome/cognome e creazione paziente
- [x] Finestra desktop nativa e collegamento sul Desktop

## Fase 1 — Anagrafica completa (CRUD)

*Obiettivo: gestire davvero i pazienti, non solo inserirli.*

- [x] **Scheda paziente**: cliccando un risultato si apre il dettaglio con tutti i dati
- [x] **Modifica paziente**: endpoint `PUT /api/pazienti/<id>` + form di modifica
- [x] **Eliminazione**: soft delete (colonna `eliminato_il`) con conferma in due clic — recuperabile azzerando la colonna
- [x] **Validazione del codice fiscale**: formato (16 caratteri, struttura, omocodia) e carattere di controllo
- [x] **Controllo duplicati**: CF uguale = bloccato; stesso nome+cognome+data di nascita = avviso con "Crea comunque"

## Fase 2 — Robustezza e protezione dei dati

*Obiettivo: non perdere mai un dato e trattarlo come dato sanitario (GDPR).*

- [x] **Backup automatico**: copia datata di `anagrafica.db` a ogni avvio (cartella `backup/`, ultime 10 copie)
- [ ] **Migrazioni dello schema**: tabella `schema_version` + script che aggiorna il DB quando cambia la struttura (serve appena aggiungeremo colonne)
- [x] **Gestione errori visibile**: banner rosso se il server non risponde; errori interni restituiti come JSON leggibile
- [x] **Log su file** (`app.log`, rotante da 500 KB): avvio, backup ed errori con traceback completo
- [ ] *(rimandato su richiesta)* **Protezione del PC**: verificare che il disco sia cifrato e che l'accesso al PC richieda password — il DB è in chiaro sul disco
- [ ] Valutare **cifratura del database** (es. SQLCipher) se il PC è condiviso

## Fase 3 — Visite e dati clinici (piano dettagliato in `docs/ARCHITETTURA.md`)

*Obiettivo: stesura veloce delle visite (prima/controllo, ambulatorio/DH) ed export Word con template.*

- [x] Definire le entità e l'architettura → vedi [docs/ARCHITETTURA.md](docs/ARCHITETTURA.md)
- [x] **Step A** — estensione anagrafica locale: luogo di nascita, indirizzo, telefono, email
- [x] **Step B** — `clinica.db` (separato, senza dati identificativi) + scheda clinica: diagnosi, esordio/diagnosi/PEG/tracheo, genetica, PAC, esami
- [x] **Step C** — motore delle maschere (form generati da JSON) + visite con bozze
- [x] **Step D** — scale riusabili: ALSFRS-R, MMT, PUMNS, con totali automatici
- [x] **Step E** — esportazione Word (docxtpl): template modificabili `visita_ambulatoriale.docx`, `day_hospital.docx`
- [x] **Step F** — velocità: precompilazione dall'ultima visita, frasi ricorrenti

## Fase 4 — Integrazione cloud (solo ID, mai dati identificativi)

*Obiettivo: l'idea di fondo del progetto — pseudonimizzazione.*

- [ ] **Definire il contratto**: quali dati (non identificativi!) salgono al cloud, associati al solo UUID
- [ ] **Separare i dati**: rivedere lo schema per marcare chiaramente cosa è "identificativo (solo locale)" e cosa è "clinico (sincronizzabile)"
- [ ] **Autenticazione** verso il backend cloud (chiave API o account)
- [ ] **Sincronizzazione**: coda locale delle modifiche da inviare, gestione offline e conflitti
- [ ] **Verifica GDPR**: anche pseudonimizzati, i dati clinici restano dati personali — informativa e base giuridica vanno chiarite prima di attivare la sincronizzazione

## Fase 5 — Qualità e distribuzione

*Obiettivo: farlo usare ad altri senza assistenza.*

- [ ] **Test automatici** (pytest) su API e validazioni — la rete di sicurezza per modificare il codice senza paura
- [x] **Porta dinamica**: se la 5000 è occupata da un altro programma l'app oggi non parte; scegliere una porta libera all'avvio
- [ ] **Icona dell'app** e nome finestra definitivi
- [ ] **Pacchetto installabile** (PyInstaller): un unico .exe senza bisogno di Python — attenzione: su questo PC gli installer MSI non funzionano, quindi distribuire come cartella/zip
- [ ] **Manuale d'uso minimo** (una pagina: avvio, backup, ripristino)

---

### Ordine suggerito per le prossime sessioni

1. Scheda paziente + modifica (Fase 1) — è ciò che manca di più all'uso quotidiano
2. Backup automatico (Fase 2) — poche righe, protegge tutto il resto
3. Validazione CF + duplicati (Fase 1)
4. Poi si decide insieme la Fase 3
