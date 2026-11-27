# Architettura — Modulo visite e dati clinici

Documento di progettazione per l'evoluzione di Ambumotoneurone: dalla sola
anagrafica a uno strumento completo per la stesura delle visite
dell'ambulatorio malattie del motoneurone.

---

## 1. Obiettivi e vincoli

1. **Velocizzare la stesura della visita**: maschere di inserimento guidate
   (prima visita / controllo, ambulatorio / day hospital), scale cliniche
   precompilabili, testi riutilizzabili.
2. **Esportazione in documento Word** con intestazione e loghi
   dell'ambulatorio, scegliendo un template (DH, visita ambulatoriale, ...);
   i template devono essere modificabili nel tempo e se ne devono poter
   aggiungere di nuovi senza toccare il codice.
3. **Confine rigido dei dati (privacy by design)**:

   | Dato | Dove vive |
   |---|---|
   | Nome, cognome, data/luogo di nascita, indirizzo, telefono, email | **Solo locale** (`anagrafica.db`) |
   | Diagnosi, date cliniche, genetica, PAC, esami, sezioni della visita, scale | **Sincronizzabile col cloud** (`clinica.db`), legato al paziente **solo tramite UUID** |
   | Documento Word esportato | Generato e salvato **in locale**: è l'unico punto in cui i due mondi si ricongiungono |

4. **Alta personalizzazione**: la struttura delle maschere (campi, sezioni,
   scale) e l'ordine con cui popolano la lettera NON sono scolpiti nel
   codice, perché cambieranno nel tempo.

## 2. Architettura dei dati: DUE database

La separazione locale/cloud non è solo una regola: è **fisica**. Due file
SQLite distinti, così ciò che parte verso il cloud non può contenere per
sbaglio dati identificativi.

### 2.1 `anagrafica.db` (esistente, solo locale) — si estende

```sql
pazienti (
    id             TEXT PRIMARY KEY,   -- UUID4, unico dato condiviso col cloud
    nome           TEXT NOT NULL,
    cognome        TEXT NOT NULL,
    data_nascita   TEXT NOT NULL,
    codice_fiscale TEXT,
    luogo_nascita  TEXT,               -- NUOVO
    indirizzo      TEXT,               -- NUOVO (residenza completa)
    telefono       TEXT,               -- NUOVO
    email          TEXT,               -- NUOVO
    creato_il      TEXT NOT NULL,
    eliminato_il   TEXT
)
```

### 2.2 `clinica.db` (nuovo, progettato per la sincronizzazione)

Nessun campo identificativo. Il legame col paziente è **solo** `paziente_id`
(l'UUID). Chi avesse in mano solo questo file non saprebbe di chi si parla.

```sql
-- Quadro clinico longitudinale del paziente (uno per paziente):
-- i dati che "attraversano" le visite e compaiono in ogni lettera.
schede_cliniche (
    paziente_id     TEXT PRIMARY KEY,  -- UUID, riferimento all'anagrafica locale
    dati            TEXT NOT NULL,     -- JSON (vedi sotto)
    aggiornata_il   TEXT NOT NULL,
    sincronizzata_il TEXT              -- per la futura sync: NULL = da inviare
)

-- Le visite vere e proprie.
visite (
    id              TEXT PRIMARY KEY,  -- UUID4
    paziente_id     TEXT NOT NULL,
    tipo            TEXT NOT NULL,     -- 'prima_visita' | 'controllo'
    setting         TEXT NOT NULL,     -- 'ambulatorio' | 'day_hospital'
    data_visita     TEXT NOT NULL,
    maschera        TEXT NOT NULL,     -- nome della maschera usata
    dati            TEXT NOT NULL,     -- JSON: le risposte della maschera
    stato           TEXT NOT NULL,     -- 'bozza' | 'completata'
    creato_il       TEXT NOT NULL,
    eliminato_il    TEXT,
    sincronizzata_il TEXT
)
```

**Perché `dati` è un JSON e non tante colonne?** Perché le maschere
cambieranno (campi aggiunti, scale nuove): con un JSON la struttura della
visita segue la maschera con cui è stata scritta, senza dover migrare la
tabella a ogni ritocco. Ogni visita ricorda quale maschera l'ha generata.

### 2.3 Contenuto della scheda clinica (JSON)

```json
{
  "diagnosi": "SLA spinale",
  "data_esordio": "2024-05-01",
  "data_diagnosi": "2024-11-10",
  "genetica": {
    "eseguita": true,
    "geni": ["C9orf72", "SOD1", "TARDBP", "FUS"],
    "stato": "risultati",          // "in_corso" | "risultati" | "non_eseguita"
    "risultato": "espansione C9orf72"
  },
  "data_peg": null,
  "data_tracheostomia": null,
  "pac": {                          // pianificazione anticipata delle cure
    "discussa": true,
    "peg": "si",                    // "incerto" | "si" | "no"
    "tracheostomia": "no",          // "incerto" | "si_elezione" | "si_urgenza" | "no"
    "fiduciario": "nominato",
    "note": "..."
  },
  "esami": {
    "rm_encefalo_midollo": "...",
    "pem_pess": "...",
    "emg_eng": "...",
    "biopsia": "..."
  }
}
```

## 3. Il motore delle maschere

Il cuore della personalizzazione. Una **maschera** è un file JSON nella
cartella `maschere/` che descrive sezioni e campi; l'app la legge e
**costruisce il form da sola**. Modificare una maschera o crearne una nuova
= modificare/creare un file, zero codice.

```
maschere/
  prima_visita.json
  controllo.json
  scale/
    alsfrs_r.json
    mmt.json
    pumns.json
```

### 3.1 Struttura di una maschera

```json
{
  "nome": "prima_visita",
  "titolo": "Prima visita",
  "sezioni": [
    { "id": "anamnesi_patologica_remota", "titolo": "Anamnesi patologica remota",
      "campi": [ { "id": "testo", "tipo": "testo_lungo" } ] },
    { "id": "anamnesi_fisiologica",  "titolo": "Anamnesi fisiologica",
      "campi": [ { "id": "testo", "tipo": "testo_lungo" } ] },
    { "id": "anamnesi_familiare",    "titolo": "Anamnesi familiare",
      "campi": [ { "id": "testo", "tipo": "testo_lungo" } ] },
    { "id": "terapia_domiciliare",   "titolo": "Terapia domiciliare",
      "campi": [ { "id": "testo", "tipo": "testo_lungo" } ] },
    { "id": "anamnesi_neurologica",  "titolo": "Anamnesi neurologica",
      "campi": [ { "id": "testo", "tipo": "testo_lungo" } ] },
    { "id": "raccordo_anamnestico",  "titolo": "Raccordo anamnestico",
      "campi": [
        { "id": "testo", "tipo": "testo_lungo" },
        { "id": "alsfrs", "tipo": "scala", "scala": "alsfrs_r", "facoltativo": true }
      ] },
    { "id": "esame_obiettivo",       "titolo": "Esame obiettivo neurologico",
      "campi": [
        { "id": "testo", "tipo": "testo_lungo" },
        { "id": "mmt",   "tipo": "scala", "scala": "mmt",   "facoltativo": true },
        { "id": "pumns", "tipo": "scala", "scala": "pumns", "facoltativo": true }
      ] },
    { "id": "consigli_prescrizioni", "titolo": "Consigli e prescrizioni",
      "campi": [ { "id": "testo", "tipo": "testo_lungo" } ] }
  ]
}
```

**Tipi di campo previsti**: `testo` (una riga), `testo_lungo` (area di
testo), `data`, `numero`, `scelta` (menu a tendina con `opzioni: [...]`),
`multiscelta`, `si_no`, `scala` (richiama una scala riusabile).

### 3.2 Le scale come mattoni riusabili

Una scala è una maschera speciale con voci a punteggio e **totale calcolato
automaticamente** (questo sì, dal codice, una volta per tutte):

```json
{
  "nome": "alsfrs_r",
  "titolo": "ALSFRS-R",
  "voci": [
    { "id": "linguaggio", "titolo": "1. Linguaggio", "min": 0, "max": 4 },
    { "id": "salivazione", "titolo": "2. Salivazione", "min": 0, "max": 4 }
    // ... le 12 voci, punteggio 0-4
  ],
  "totale": { "etichetta": "Totale ALSFRS-R", "max": 48 }
}
```

Stessa logica per MMT (distretti muscolari con punteggio MRC 0-5, per lato)
e PUMNS. Aggiungere una scala per le paraparesi spastiche = aggiungere un
file JSON in `maschere/scale/`.

### 3.3 Velocizzare la stesura

- **Precompilazione**: aprendo una visita di controllo, i campi longitudinali
  (terapia domiciliare, scheda clinica) partono dai valori dell'ultima
  visita: si corregge, non si riscrive.
- **Bozze**: una visita si salva come `bozza` e si riprende dopo; diventa
  `completata` quando la firmi.
- **Frasi ricorrenti** (fase successiva): archivio di testi standard
  richiamabili nei campi lunghi.

## 4. Esportazione in Word con template

### 4.1 Tecnologia: `docxtpl`

Libreria Python che unisce python-docx e Jinja2: il template è un **vero
file Word** con dentro segnaposto tipo `{{ paziente.nome }}`. Vantaggi
decisivi per i requisiti:

- loghi, carta intestata, stili, piè di pagina si fanno **in Word**, non nel codice;
- chiunque in ambulatorio può ritoccare un template (è un .docx);
- aggiungere un template = copiare un file nella cartella;
- **l'ordine delle sezioni nella lettera lo decide il template**, spostando i segnaposto.

```
template_lettere/
  visita_ambulatoriale.docx
  day_hospital.docx
  ...aggiungibili a piacere
```

### 4.2 Dentro un template

```
{{ intestazione con logo — normale contenuto Word }}

Paziente: {{ paziente.cognome }} {{ paziente.nome }}
Nato/a a {{ paziente.luogo_nascita }} il {{ paziente.data_nascita }}
Residente: {{ paziente.indirizzo }}

Diagnosi: {{ scheda.diagnosi }} (esordio {{ scheda.data_esordio }},
diagnosi {{ scheda.data_diagnosi }})

{% for sezione in visita.sezioni %}
{{ sezione.titolo }}
{{ sezione.testo }}
{% endfor %}

... oppure sezioni richiamate una per una, nell'ordine voluto:
{{ visita.esame_obiettivo }}
```

### 4.3 Flusso di esportazione (tutto in locale)

1. Dalla visita si preme "Esporta" e si sceglie il template;
2. l'app legge: anagrafica (locale) + scheda clinica + visita (clinica);
3. `docxtpl` compila il template → `esportazioni/Cognome_Nome_2026-07-11_DH.docx`;
4. il file si apre in Word per gli ultimi ritocchi e la stampa/firma.

I dati identificativi entrano SOLO in questo documento locale: nel
database clinico (e quindi nel futuro cloud) non compaiono mai.

## 5. Interfaccia (evoluzione della pagina attuale)

- **Scheda paziente** (esistente) si arricchisce: nuovi campi anagrafici +
  riquadro "Quadro clinico" (scheda clinica) + **elenco visite** del paziente.
- **Nuova visita**: bottone nella scheda → scelta tipo (prima/controllo) e
  setting (ambulatorio/DH) → form generato dalla maschera, salvataggio bozza.
- **Editor visita**: sezioni una sotto l'altra, scale apribili a richiesta,
  totali calcolati in automatico.
- **Esporta**: menu con i template trovati nella cartella `template_lettere/`.

## 6. Sincronizzazione cloud (fase finale)

- Solo `clinica.db` si sincronizza; candidato: **Google Firestore**
  (regione EU) con autenticazione.
- I campi `sincronizzata_il` fanno da coda: NULL = record da inviare;
  l'app funziona sempre anche offline.
- ⚠️ Nota GDPR da affrontare quando ci arriveremo: anche pseudonimizzati,
  i dati clinici restano dati personali sanitari — servono base giuridica,
  informativa e contratto di trattamento (DPA) col fornitore cloud.

## 7. Piano di implementazione (uno step alla volta)

| Step | Contenuto | Fatto quando... |
|---|---|---|
| **A** | Estensione anagrafica locale: nuovi campi (luogo nascita, indirizzo, telefono, email) in DB, scheda e form | i nuovi campi si salvano e ricompaiono |
| **B** | `clinica.db` + scheda clinica paziente (diagnosi, date, genetica, PAC, esami) con form dedicato nella scheda paziente | il quadro clinico si compila e si rilegge |
| **C** | Motore delle maschere: rendering del form da JSON + visite (crea/riapri/bozza) + elenco visite nella scheda | una prima visita si scrive tutta dall'app |
| **D** | Scale riusabili (ALSFRS-R, MMT, PUMNS) con punteggi automatici, richiamabili dalle maschere | la scala si compila e il totale si calcola da solo |
| **E** | Esportazione Word con docxtpl + primi due template (ambulatoriale, DH) + cartella `template_lettere/` | dalla visita esce un .docx con logo e dati giusti |
| **F** | Rifiniture per la velocità: precompilazione dal controllo precedente, frasi ricorrenti | scrivere un controllo richiede pochi minuti |
| **G** | Sincronizzazione cloud di `clinica.db` (Google, regione EU) | i dati clinici salgono legati al solo UUID |

Nuova dipendenza prevista allo step E: `docxtpl`.
