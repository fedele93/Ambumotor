# Ripresa Progetto — Ambumotoneurone

> Ultimo aggiornamento: 2026-07-12 (sessione di ripresa)
> Stato: Fase 3 completata. Vedi CHECKLIST_FASE3.md per il dettaglio verificato.
>
> Nota: i "Task A e Task B" citati sotto risultavano GIÀ implementati nel codice.
> In questa sessione sono stati chiusi gli ultimi 3 punti (vedi CHECKLIST_FASE3.md):
> 1. `log` mancante in clinica.py — corretto
> 2. Export Word ora tollera sezioni mancanti + autoescape XML — corretto
> 3. `mas.json` creato (scala MAS + auto-calcolo PUMNS) — verificato
>
> Da fare ancora: verifica dal vivo nell'app (scala MAS, grafici peso/FVC),
> poi eventuale test automatico dell'export.

## Cosa funziona ora

- ✅ I pazienti si visualizzano e si salvano (bug `chiamaApi` corretto)
- ✅ Frasi rapide: gestione completa (Impostazioni + salvataggio al volo)
- ✅ Associazioni scale-testo: personalizzabili nelle Impostazioni
- ✅ Sintesi automatica scale in tempo reale con delimitatori
- ✅ Grafici longitudinali offline (Chart.js locale)
- ✅ Allegati PDF nelle visite
- ✅ Navbar con schermata Impostazioni dedicata
- ✅ Gestione template Word (upload, lista, apertura cartella)
- ✅ Esportazione Word funzionante
- ✅ Anti-cache sulle API (headers + timestamp in chiamaApi)

## Cosa manca (2 task)

### Task A — Elenco interattivo dei tag template nell'UI
Aggiungere in Impostazioni > Gestione Template una tabella con tutti i
tag `{{ ... }}` utilizzabili nei documenti Word, con descrizione e
pulsante "Copia negli appunti".

### Task B — Generatore modello di riferimento
Pulsante che genera un file `modello_riferimento.docx` contenente tutti
i tag pronti all'uso, salvato in `template_lettere/`.

## Come riprendere

Il piano dettagliato con codice, file da modificare e istruzioni è in:
`C:\Users\Fedel\.gemini\antigravity\brain\c0202830-8769-4ab9-8d05-0610d98f35d9\implementation_plan.md`

Comando per riprendere:
```
Implementa il Task A e il Task B descritti nel piano di ripresa
```
