# Checklist Attività — Fase 3: Scale Cliniche, Parametri Medici e Anagrafica

> Stato verificato contro il codice il 2026-07-12.
> Legenda: [x] fatto e verificato nel codice · [ ] mancante · ⚠️ presente ma non funzionante per dipendenza mancante

## Fase A: Scale Cliniche e Tooltips

- [ ] Creare definizioni scale JSON in `maschere/scale/`:
  - [x] `sara.json` (Scale for the Assessment and Rating of Ataxia)
  - [x] `sprs.json` (Spastic Paraplegia Rating Scale)
  - [x] `plsfrs.json` (Primary Lateral Sclerosis Functional Rating Scale)
  - [x] `mas.json` (Modified Ashworth Scale con Ipotono) — **CREATO (2026-07-12)**
        4 voci (arto sup/inf dx/sx), opzioni: -1 (ipotono), 0, 1, 1+ (=1.5), 2, 3, 4
- [x] Integrare le scale nelle maschere `prima_visita.json` e `controllo.json`
      (verificato: entrambe incorporano ora la definizione MAS)
- [x] Implementare auto-calcolo PUMNS da MAS in `templates/index.html`
      (index.html:1922 — ora attivo; mappatura verificata: -1/0/1→0, 1.5/2/3→1, 4→2)
- [x] Aggiungere supporto per opzioni personalizzate (`opzioni`) in `creaScala()`
- [x] Creare i tooltip (i) per la legenda dei punteggi da `cacheAssociazioni`

## Fase B: Parametri Clinici (Peso, FVC)

- [x] Aggiornare `SCHEDA_VUOTA` in `clinica.py` con `peso_buona_salute` (clinica.py:392)
- [x] Aggiungere il campo `peso_buona_salute` a `form-clinica` nell'UI
- [x] Aggiungere sezione `parametri_clinici` alle maschere `prima_visita.json` e `controllo.json`
- [x] Aggiornare `andamento_clinico` in `clinica.py` per estrarre peso e FVC (clinica.py:1153-1175)
- [x] Modificare i grafici Chart.js in `templates/index.html` per visualizzare curve di peso e FVC su assi dedicati

## Fase C: Gestione Medici ed Età

- [x] Creare tabella `medici` in `clinica.py` e definire API REST (GET `/api/medici` + POST)
- [x] Aggiungere interfaccia multi-selezionatore medici e pulsante per nuovo medico al volo
- [x] Calcolare e visualizzare l'età del paziente nella scheda e al momento della visita
- [x] Filtrare le frasi rapide per renderle contestuali alla sezione (`sezione_id`)

---

## ⚠️ Bug reali trovati (fuori checklist, ma bloccanti)

Rilevati dal log dell'ultima esecuzione (2026-07-12 20:43) e dall'analisi del codice:

1. ~~**`log` non definito in `clinica.py`**~~ ✅ **CORRETTO (2026-07-12)** —
   aggiunti `import logging` (riga 14) e `log = logging.getLogger(__name__)`
   (riga 24). I gestori d'errore a righe 847 e 1123 ora loggano il traceback
   e restituiscono JSON pulito invece di crashare con `NameError`.
2. ~~**Export Word non tollera sezioni mancanti**~~ ✅ **CORRETTO (2026-07-12)** —
   in `esporta_visita` (clinica.py ~823) l'export ora usa un ambiente Jinja
   con `ChainableUndefined` (i tag verso sezioni assenti in quella visita —
   es. `modello_riferimento.docx` usato su un "controllo" — vengono resi vuoti
   invece di far fallire tutto) e `autoescape=True` (protegge l'XML del .docx
   dai caratteri `&`, `<`, `>` in nomi e testi liberi: era un bug latente).
   Verificato rendendo il template reale con sezione mancante e nome con `&`.
3. ~~**`mas.json` mancante**~~ ✅ **CORRETTO (2026-07-12)** — creato con i valori
   clinici confermati dal medico (Ashworth `-1` ipotono … `4`, con `1+`=1.5) e
   la mappatura verso PUMNS. Verificato che la scala si carica nelle maschere e
   che l'auto-calcolo PUMNS funziona.

## Prossimi step suggeriti (uno alla volta)

1. Correggere `log` mancante in `clinica.py` (2 righe, rischio zero)
2. Rendere l'export Word robusto alle sezioni/tag mancanti
3. Creare `mas.json` insieme, confermando prima i valori clinici
