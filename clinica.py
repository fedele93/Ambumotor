"""
Modulo dati clinici — il lato "sincronizzabile" dell'applicazione.

Tutto cio' che sta in clinica.db e' progettato per poter salire un domani
verso il cloud: per questo NON contiene alcun dato identificativo.
L'unico legame col paziente e' il suo UUID (paziente_id), che da solo
non rivela nulla; nome e indirizzo restano in anagrafica.db, solo locale.

La separazione e' fisica (due file diversi) proprio perche' sia
impossibile far "scappare" per errore un nome nel cloud.
"""

import csv
import io
import json
import logging
import sqlite3
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from flask import g, jsonify, request, send_file

import config
from app import app

log = logging.getLogger(__name__)

CLINICA_PATH = config.CLINICA_DB
MASCHERE_PATH = Path(__file__).parent / "maschere"


# ---------------------------------------------------------------------------
# Gestione del database clinico
# ---------------------------------------------------------------------------

def get_clinica():
    """Connessione a clinica.db (WAL) per la richiesta corrente."""
    if "clinica" not in g:
        g.clinica = config.connetti_sqlite(CLINICA_PATH)
    return g.clinica


@app.teardown_appcontext
def close_clinica(exception):
    db = g.pop("clinica", None)
    if db is not None:
        db.close()


def init_clinica():
    """Crea le tabelle cliniche se non esistono."""
    conn = config.connetti_sqlite(CLINICA_PATH)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schede_cliniche (
                paziente_id      TEXT PRIMARY KEY,
                dati             TEXT NOT NULL,
                aggiornata_il    TEXT NOT NULL,
                sincronizzata_il TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS visite (
                id               TEXT PRIMARY KEY,
                paziente_id      TEXT NOT NULL,
                tipo             TEXT NOT NULL,
                setting          TEXT NOT NULL,
                data_visita      TEXT NOT NULL,
                maschera         TEXT NOT NULL,
                dati             TEXT NOT NULL,
                stato            TEXT NOT NULL,
                creato_il        TEXT NOT NULL,
                eliminato_il     TEXT,
                sincronizzata_il TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS frasi_rapide (
                id   TEXT PRIMARY KEY,
                testo TEXT NOT NULL
            )
            """
        )
        try:
            conn.execute("ALTER TABLE frasi_rapide ADD COLUMN sezione_id TEXT DEFAULT 'generale'")
        except sqlite3.OperationalError:
            pass

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS medici (
                id   TEXT PRIMARY KEY,
                nome TEXT NOT NULL UNIQUE
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS associazioni_scale (
                scala     TEXT NOT NULL,
                voce_id   TEXT NOT NULL,
                punteggio INTEGER NOT NULL,
                testo     TEXT NOT NULL,
                PRIMARY KEY (scala, voce_id, punteggio)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS esami_neurofisiologia (
                id               TEXT PRIMARY KEY,
                paziente_id      TEXT NOT NULL,
                data_esame       TEXT NOT NULL,
                sede_esecuzione  TEXT,
                note             TEXT,
                dati             TEXT NOT NULL,
                creato_il        TEXT NOT NULL,
                aggiornato_il    TEXT NOT NULL,
                eliminato_il     TEXT,
                sincronizzata_il TEXT
            )
            """
        )
        _inizializza_dati_default(conn)
        conn.commit()
    finally:
        conn.close()


def _inizializza_dati_default(conn):
    # 1. Popola le frasi rapide di default se la tabella è vuota
    esistenti_frasi = conn.execute("SELECT COUNT(*) FROM frasi_rapide").fetchone()[0]
    if esistenti_frasi == 0:
        frasi = [
            "Paziente vigile, collaborante, orientato nei tre parametri dello spazio e del tempo.",
            "EON: Stazionario rispetto al precedente controllo clinico.",
            "Non si segnalano variazioni significative nella forza o nella funzionalità respiratoria.",
            "Terapia domiciliare ben tollerata, non si segnalano effetti collaterali.",
            "Fascicolazioni diffuse a carico dei quattro arti, prevalenti ai distretti distali.",
            "Riflessi osteotendinei vivaci, simmetrici. Segno di Babinski bilaterale.",
            "Al momento non si segnalano segni clinici di disfagia o disfonia.",
            "Si consiglia di proseguire con i controlli specialistici programmati e monitoraggio della saturazione notturna."
        ]
        for frase in frasi:
            conn.execute("INSERT INTO frasi_rapide (id, testo) VALUES (?, ?)", (str(uuid.uuid4()), frase))

    # 2. Popola le associazioni scale se la tabella è v    # 2. Popola le associazioni scale per ciascuna scala se non presenti
    def popola_se_vuota(scala_nome, lista_assoc):
        c = conn.execute("SELECT COUNT(*) FROM associazioni_scale WHERE scala = ?", (scala_nome,)).fetchone()[0]
        if c == 0:
            conn.executemany(
                "INSERT INTO associazioni_scale (scala, voce_id, punteggio, testo) VALUES (?, ?, ?, ?)",
                lista_assoc
            )

    # ALSFRS-R (0-4)
    alsfrs_defaults = {
        "linguaggio": {
            4: "Linguaggio normale",
            3: "Lieve compromissione dell'eloquio, del tutto comprensibile",
            2: "Eloquio comprensibile solo con ripetizioni",
            1: "Linguaggio associato a comunicazione non verbale",
            0: "Assenza di linguaggio utile"
        },
        "salivazione": {
            4: "Salivazione normale",
            3: "Lieve eccesso di saliva",
            2: "Moderata scialorrea con possibile scialorrea notturna",
            1: "Marcata scialorrea, richiede tamponamento costante",
            0: "Scialorrea grave, perdita continua di saliva"
        },
        "deglutizione": {
            4: "Deglutizione normale",
            3: "Occasionali episodi di soffocamento",
            2: "Necessità di modificare la consistenza dei cibi (semisolidi)",
            1: "Necessità di alimentazione assistita (PEG parziale)",
            0: "Alimentazione esclusiva via PEG (nulla per bocca)"
        },
        "scrittura": {
            4: "Scrittura normale",
            3: "Scrittura lenta ma leggibile",
            2: "Scrittura molto lenta o parzialmente leggibile",
            1: "Incapace di scrivere, può impugnare la penna",
            0: "Incapace di impugnare la penna"
        },
        "tagliare_cibo": {
            4: "Capacità di tagliare il cibo normale",
            3: "Lento ma indipendente nell'uso delle posate",
            2: "Richiede aiuto per tagliare il cibo, si alimenta da solo",
            1: "Alimentazione assistita o cibo sminuzzato",
            0: "Necessità di essere completamente imboccato"
        },
        "vestirsi_igiene": {
            4: "Vestizione ed igiene personale normali",
            3: "Lento ma indipendente nelle attività quotidiane",
            2: "Richiede aiuto per compiti fini (bottoni, lacci)",
            1: "Richiede assistenza parziale nelle cure personali",
            0: "Dipendenza totale nelle cure personali e vestizione"
        },
        "girarsi_letto": {
            4: "Capacità di girarsi nel letto normale",
            3: "Lento ma indipendente nel girarsi e sistemare coperte",
            2: "Difficoltà notevoli a girarsi senza aiuto",
            1: "Può iniziare il movimento ma richiede aiuto",
            0: "Completamente dipendente per il posizionamento nel letto"
        },
        "deambulazione": {
            4: "Deambulazione normale",
            3: "Lieve difficoltà nel cammino",
            2: "Deambulazione possibile solo con ausili (bastone, deambulatore)",
            1: "Deambulazione limitata a brevissimi tratti assistiti",
            0: "Allettato o costretto in sedia a rotelle"
        },
        "salire_scale": {
            4: "Capacità di salire le scale normale",
            3: "Lento o con necessità di appoggio al corrimano",
            2: "Difficoltà marcata, richiede accompagnatore o ausili",
            1: "Salita delle scale possibile solo con assistenza fisica diretta",
            0: "Incapace di salire le scale"
        },
        "dispnea": {
            4: "Assenza di dispnea",
            3: "Dispnea solo sotto sforzo moderato",
            2: "Dispnea sotto sforzo minimo o durante il cammino in piano",
            1: "Dispnea a riposo",
            0: "Dispnea grave a riposo"
        },
        "ortopnea": {
            4: "Assenza di ortopnea",
            3: "Lieve ortopnea, necessita di 2 o più cuscini per dormire",
            2: "Dorme semiseduto a causa di ortopnea",
            1: "Grave ortopnea, può riposare solo in posizione seduta",
            0: "Incapace di dormire per ortopnea"
        },
        "insufficienza_respiratoria": {
            4: "Nessuna insufficienza respiratoria",
            3: "Uso occasionale di ventilazione non invasiva (NIV)",
            2: "Uso continuo di NIV durante la notte",
            1: "Uso continuo di NIV diurna e notturna",
            0: "Uso di ventilazione invasiva (tracheostomia)"
        }
    }
    alsfrs_assoc = []
    for voce_id, punteggi in alsfrs_defaults.items():
        for punt, t in punteggi.items():
            alsfrs_assoc.append(("alsfrs_r", voce_id, punt, t))
    popola_se_vuota("alsfrs_r", alsfrs_assoc)
            
    # MMT (0-5)
    mmt_muscoli = [
        "abduzione_spalla", "flessione_gomito", "estensione_polso",
        "flessione_anca", "estensione_ginocchio", "dorsiflessione_caviglia"
    ]
    mmt_assoc = []
    for muscolo in mmt_muscoli:
        for lato in ["dx", "sx"]:
            voce_id = f"{muscolo}_{lato}"
            lato_str = "DX" if lato == "dx" else "sx"
            muscolo_label = muscolo.replace("_", " ").capitalize()
            
            mmt_defaults = {
                5: f"{muscolo_label} {lato_str}: forza normale contro resistenza (5/5)",
                4: f"{muscolo_label} {lato_str}: forza ridotta contro resistenza (4/5)",
                3: f"{muscolo_label} {lato_str}: movimento possibile solo contro gravità (3/5)",
                2: f"{muscolo_label} {lato_str}: movimento possibile solo a gravità eliminata (2/5)",
                1: f"{muscolo_label} {lato_str}: accenno di contrazione muscolare senza movimento (1/5)",
                0: f"{muscolo_label} {lato_str}: assenza totale di contrazione (0/5)"
            }
            for punt, t in mmt_defaults.items():
                mmt_assoc.append(("mmt", voce_id, punt, t))
    popola_se_vuota("mmt", mmt_assoc)

    # PUMNS (0-1 o 0-2)
    pumns_defaults = {
        "bulbare_jaw_jerk": {0: "Riflesso masseterino assente/normale", 1: "Presenza di riflesso masseterino patologicamente vivace"},
        "bulbare_facial_reflex": {0: "Riflessi facciali normali", 1: "Presenza di riflesso facciale esagerato"},
        "bulbare_palmomental": {0: "Segno palmomentoniero assente", 1: "Presenza di segno palmomentoniero positivo"},
        "bulbare_cns_ls": {0: "Labilità emotiva assente/lieve", 1: "Presenza di labilità emotiva patologica (CNS-LS >= 13)"},
        
        "arto_sup_tricipitale_dx": {0: "Riflesso tricipitale DX normale/assente", 1: "Riflesso tricipitale DX vivace/iperattivo"},
        "arto_sup_bicipitale_dx": {0: "Riflesso bicipitale DX normale/assente", 1: "Riflesso bicipitale DX vivace/iperattivo"},
        "arto_sup_flessori_dita_dx": {0: "Riflesso flessori dita DX normale/assente", 1: "Riflesso flessori dita DX vivace/iperattivo"},
        "arto_sup_hoffmann_dx": {0: "Segno di Hoffmann DX assente", 1: "Segno di Hoffmann DX presente"},
        "arto_sup_clono_dx": {0: "Clono arto sup DX assente", 1: "Presenza di clono all'arto superiore DX"},
        "arto_sup_spasticita_dx": {0: "Tono muscolare arto sup DX normale", 1: "Spasticità lieve/moderata arto sup DX (Ashworth 2-3)", 2: "Spasticità grave arto sup DX (Ashworth 4-5)"},
        
        "arto_sup_tricipitale_sx": {0: "Riflesso tricipitale SX normale/assente", 1: "Riflesso tricipitale SX vivace/iperattivo"},
        "arto_sup_bicipitale_sx": {0: "Riflesso bicipitale SX normale/assente", 1: "Riflesso bicipitale SX vivace/iperattivo"},
        "arto_sup_flessori_dita_sx": {0: "Riflesso flessori dita SX normale/assente", 1: "Riflesso flessori dita SX vivace/iperattivo"},
        "arto_sup_hoffmann_sx": {0: "Segno di Hoffmann SX assente", 1: "Segno di Hoffmann SX presente"},
        "arto_sup_clono_sx": {0: "Clono arto sup SX assente", 1: "Presenza di clono all'arto superiore SX"},
        "arto_sup_spasticita_sx": {0: "Tono muscolare arto sup SX normale", 1: "Spasticità ipertono arto sup SX (Ashworth 2-3)", 2: "Spasticità grave arto sup SX (Ashworth 4-5)"},
        
        "arto_inf_rotuleo_dx": {0: "Riflesso rotuleo DX normale/assente", 1: "Riflesso rotuleo DX vivace/iperattivo"},
        "arto_inf_adduzione_dx": {0: "Adduzione crociata DX assente", 1: "Presenza di adduzione crociata DX"},
        "arto_inf_achilleo_dx": {0: "Riflesso achilleo DX normale/assente", 1: "Riflesso achilleo DX vivace/iperattivo"},
        "arto_inf_babinski_dx": {0: "Segno di Babinski DX assente", 1: "Segno di Babinski DX presente"},
        "arto_inf_clono_dx": {0: "Clono arto inf DX assente", 1: "Presenza di clono all'arto inferiore DX"},
        "arto_inf_spasticita_dx": {0: "Tono muscolare arto inf DX normale", 1: "Spasticità ipertono arto inf DX (Ashworth 2-3)", 2: "Spasticità grave arto inf DX (Ashworth 4-5)"},
        
        "arto_inf_rotuleo_sx": {0: "Riflesso rotuleo SX normale/assente", 1: "Riflesso rotuleo SX vivace/iperattivo"},
        "arto_inf_adduzione_sx": {0: "Adduzione crociata SX assente", 1: "Presenza di adduzione crociata SX"},
        "arto_inf_achilleo_sx": {0: "Riflesso achilleo SX normale/assente", 1: "Riflesso achilleo SX vivace/iperattivo"},
        "arto_inf_babinski_sx": {0: "Segno di Babinski SX assente", 1: "Segno di Babinski SX presente"},
        "arto_inf_clono_sx": {0: "Clono arto inf SX assente", 1: "Presenza di clono all'arto inferiore SX"},
        "arto_inf_spasticita_sx": {0: "Tono muscolare arto inf SX normale", 1: "Spasticità ipertono arto inf SX (Ashworth 2-3)", 2: "Spasticità grave arto inf SX (Ashworth 4-5)"}
    }
    pumns_assoc = []
    for voce_id, punteggi in pumns_defaults.items():
        for punt, t in punteggi.items():
            pumns_assoc.append(("pumns", voce_id, punt, t))
    popola_se_vuota("pumns", pumns_assoc)
            
    # 4. SARA (ataxia scale)
    sara_voci = {
        "gait": {0: "Andatura normale", 1: "Lieve instabilità (visibile dopo 10 passi)", 2: "Evidente instabilità (cammina senza appoggio)", 3: "Richiede appoggio unilaterale", 4: "Richiede deambulatore/appoggio bilaterale", 5: "Cammina solo con assistenza di una persona", 6: "Incapace di camminare anche assistito", 7: "Utilizza carrozzina", 8: "Allettato / grave compromissione"},
        "stance": {0: "Stazione eretta normale", 1: "Lieve oscillazione a piedi uniti", 2: "Evidente oscillazione a piedi uniti", 3: "Stabile a piedi paralleli (distanza < 10cm)", 4: "Oscillazione a piedi paralleli", 5: "Stabile solo a base allargata (distanza > 30cm)", 6: "Incapace di mantenere la stazione eretta"},
        "sitting": {0: "Posizione seduta normale", 1: "Lieve oscillazione del tronco", 2: "Evidente oscillazione (non mantiene le braccia distese)", 3: "Richiede appoggio delle mani per sedersi", 4: "Incapace di stare seduto senza supporto"},
        "speech": {0: "Linguaggio normale", 1: "Lieve disartria (comprensione normale)", 2: "Disartria moderata (comprensione parziale)", 3: "Eloquio rallentato / marcatamente disartrico", 4: "Eloquio quasi incomprensibile", 5: "Eloquio del tutto incomprensibile", 6: "Mutismo / afonia"}
    }
    sara_assoc = []
    for voce_id, descrizioni in sara_voci.items():
        for punt, desc in descrizioni.items():
            sara_assoc.append(("sara", voce_id, punt, desc))
            
    sara_bilaterali = ["finger_chase", "nose_finger", "hand_movements", "heel_shin"]
    for b in sara_bilaterali:
        for lato in ["sx", "dx"]:
            v_id = f"{b}_{lato}"
            lato_str = "SX" if lato == "sx" else "DX"
            for punt in range(5):
                sara_assoc.append(("sara", v_id, punt, f"Prova {b.replace('_', ' ')} {lato_str}: Grado {punt}"))
    popola_se_vuota("sara", sara_assoc)

    # 5. SPRS (Spastic Paraplegia Rating Scale)
    sprs_voci = [
        "distanza_cammino", "qualita_deambulazione", "velocita_cammino_corsa",
        "salire_scale", "alzarsi_sedia", "stazione_eretta", "spasticita_adduttori_anca",
        "spasticita_flessori_ginocchio", "spasticita_estensori_caviglia",
        "ipostenia_flessori_anca", "ipostenia_estensori_caviglia",
        "sensibilita_vibratoria", "funzione_vescicale"
    ]
    sprs_assoc = []
    for voce_id in sprs_voci:
        v_label = voce_id.replace("_", " ").capitalize()
        for punt in range(5):
            desc_sprs = {
                0: f"{v_label}: normale / assenza di sintomi",
                1: f"{v_label}: compromissione lieve / sintomi minimi",
                2: f"{v_label}: compromissione moderata",
                3: f"{v_label}: compromissione grave",
                4: f"{v_label}: compromissione estrema / perdita funzionale"
            }
            sprs_assoc.append(("sprs", voce_id, punt, desc_sprs[punt]))
    popola_se_vuota("sprs", sprs_assoc)

    # 6. PLSFRS (Primary Lateral Sclerosis Functional Rating Scale)
    plsfrs_voci_6 = [
        "linguaggio", "salivazione", "deglutizione", "scrittura", "tagliare_cibo",
        "vestirsi_igiene", "girarsi_letto", "deambulazione", "salire_scale", "dispnea"
    ]
    plsfrs_voci_4 = ["ortopnea", "insufficienza_respiratoria"]
    plsfrs_assoc = []
    for voce_id in plsfrs_voci_6:
        v_label = voce_id.replace("_", " ").capitalize()
        for punt in range(7):
            plsfrs_assoc.append(("plsfrs", voce_id, punt, f"{v_label}: Grado {punt}/6"))
    for voce_id in plsfrs_voci_4:
        v_label = voce_id.replace("_", " ").capitalize()
        for punt in range(5):
            plsfrs_assoc.append(("plsfrs", voce_id, punt, f"{v_label}: Grado {punt}/4"))
    popola_se_vuota("plsfrs", plsfrs_assoc)

    # 7. MAS (Modified Ashworth Scale con Ipotono)
    mas_arti = ["arto_sup_dx", "arto_sup_sx", "arto_inf_dx", "arto_inf_sx"]
    mas_defaults = {
        -1.0: "Ipotonia (tono ridotto / flaccidità)",
        0.0: "Tono muscolare normale (Normotono)",
        1.0: "Lieve aumento del tono (catch e rilascio o minima resistenza)",
        1.5: "Lieve aumento del tono (catch seguito da resistenza < 50% ROM)",
        2.0: "Marcato aumento del tono (mobilizzazione passiva facile)",
        3.0: "Considerevole aumento del tono (mobilizzazione passiva difficile)",
        4.0: "Rigidità dell'arto in flessione o estensione"
    }
    mas_assoc = []
    for arto in mas_arti:
        for punt, desc in mas_defaults.items():
            mas_assoc.append(("mas", arto, punt, desc))
    popola_se_vuota("mas", mas_assoc)

    # 3. Popola i medici di default se la tabella è vuota
    esistenti_medici = conn.execute("SELECT COUNT(*) FROM medici").fetchone()[0]
    if esistenti_medici == 0:
        medici_default = [
            "Dr. Rossi Mario",
            "Dr.ssa Bianchi Giulia",
            "Dr. Verdi Francesco"
        ]
        for m in medici_default:
            conn.execute("INSERT OR IGNORE INTO medici (id, nome) VALUES (?, ?)", (str(uuid.uuid4()), m))


# ---------------------------------------------------------------------------
# API scheda clinica
# ---------------------------------------------------------------------------

# La struttura "vuota" del quadro clinico: il client la riceve quando il
# paziente non ha ancora una scheda, cosi' il form ha sempre tutti i campi.
SCHEDA_VUOTA = {
    "diagnosi": "",
    "criterio_diagnostico": "",
    "data_esordio": "",
    "sede_esordio": "",
    "lato_esordio": "",
    "segni_iniziali": [],
    "data_diagnosi": "",
    "data_niv": "",
    "data_peg": "",
    "data_tracheostomia": "",
    "altezza_cm": "",
    "peso_buona_salute": "",
    "anni_istruzione": "",
    "terapie_specifiche": {
        "riluzolo": "no",          # "no" | "si" | "sospeso"
        "data_riluzolo": "",
        "altre": "",
    },
    "stato_paziente": {
        "stato": "in_follow_up",   # "in_follow_up" | "deceduto" | "perso_follow_up" | "trasferito"
        "data_decesso": "",
        "note": "",
    },
    "familiarita": {
        "sla": False,
        "demenza": False,
        "parkinson": False,
        "note": "",
    },
    "biobanca": {
        "dna": False,
        "csf": False,
        "siero_plasma": False,
        "biopsia": False,
        "note": "",
    },
    "stile_vita": {
        "professione": "",
        "esposizioni": [],
        "fumo": "non_noto",        # "non_noto" | "mai" | "ex" | "attuale"
        "pack_years": "",
        "alcol": "non_noto",       # "non_noto" | "no" | "moderato" | "elevato"
        "sport_intenso": "no",     # "no" | "si"
        "sport_note": "",
        "traumi_maggiori": "no",   # "no" | "si"
        "traumi_note": "",
    },
    "genetica": {
        "stato_generale": "non_eseguita",
        "geni": [
            {"nome": "C9orf72", "stato": "non_eseguito", "esito": "", "mutazione": ""},
            {"nome": "SOD1", "stato": "non_eseguito", "esito": "", "mutazione": ""},
            {"nome": "TARDBP", "stato": "non_eseguito", "esito": "", "mutazione": ""},
            {"nome": "FUS", "stato": "non_eseguito", "esito": "", "mutazione": ""}
        ]
    },
    "pac": {
        "discussa": "no",          # "no" | "si"
        "peg": "non_discusso",     # "non_discusso" | "incerto" | "si" | "no"
        "tracheostomia": "non_discusso",
        #                ^ "non_discusso" | "incerto" | "si_elezione"
        #                  | "si_urgenza" | "no"
        "fiduciario": "",
        "note": "",
    },
    "esami": {"rm_encefalo_midollo": "", "pem_pess": "", "emg_eng": "", "biopsia": ""},
}


def _copia_scheda_vuota():
    return json.loads(json.dumps(SCHEDA_VUOTA))


def _calcola_bmi(peso, altezza_cm):
    """Restituisce il BMI arrotondato a 1 decimale, o '' se dati mancanti/non validi."""
    try:
        p = float(peso)
        h = float(altezza_cm)
        if p <= 0 or h <= 0:
            return ""
        h_m = h / 100.0
        return round(p / (h_m * h_m), 1)
    except (ValueError, TypeError):
        return ""


def _normalizza_scheda(dati):
    """Garantisce che una scheda esistente contenga tutti i campi nuovi con i default corretti."""
    if not isinstance(dati, dict):
        return _copia_scheda_vuota()
    base = _copia_scheda_vuota()
    for k, default_val in base.items():
        if k not in dati or dati[k] is None:
            dati[k] = default_val
        elif isinstance(default_val, dict) and isinstance(dati[k], dict) and k != "genetica":
            for sk, sv in default_val.items():
                if sk not in dati[k] or dati[k][sk] is None:
                    dati[k][sk] = sv
    _migra_genetica_vecchia(dati)
    return dati


def _migra_genetica_vecchia(dati):
    """Verifica se la genetica ha la vecchia struttura (stringa piatta) e la migra al nuovo formato ad array."""
    if not dati:
        return
    if "genetica" in dati:
        g = dati["genetica"]
        if isinstance(g, dict) and "stato_generale" not in g:
            # Vecchio formato
            vecchio_stato = g.get("stato", "non_eseguita")
            vecchi_geni = g.get("geni", "")
            vecchio_risultato = g.get("risultato", "")
            
            nuovi_geni = []
            # Dividi per virgola se c'era qualcosa
            geni_list = [x.strip() for x in vecchi_geni.split(",") if x.strip()]
            if not geni_list:
                geni_list = ["C9orf72", "SOD1", "TARDBP", "FUS"]
                
            for nome in geni_list:
                esito = ""
                mutazione = ""
                stato = "non_eseguito"
                
                if vecchio_stato == "risultati":
                    stato = "refertato"
                    # Se il vecchio risultato conteneva questo gene o era positivo
                    if vecchio_risultato and nome.lower() in vecchio_risultato.lower():
                        esito = "mutato"
                        mutazione = vecchio_risultato
                    else:
                        esito = "negativo"
                elif vecchio_stato == "in_corso":
                    stato = "in_corso"
                    
                nuovi_geni.append({
                    "nome": nome,
                    "stato": stato,
                    "esito": esito,
                    "mutazione": mutazione
                })
                
            dati["genetica"] = {
                "stato_generale": vecchio_stato,
                "geni": nuovi_geni
            }
    else:
        # Se manca del tutto il campo genetica
        dati["genetica"] = _copia_scheda_vuota()["genetica"]


@app.get("/api/clinica/<paziente_id>/scheda")
def leggi_scheda_clinica(paziente_id):
    """Restituisce il quadro clinico del paziente (o la struttura vuota)."""
    riga = get_clinica().execute(
        "SELECT dati, aggiornata_il FROM schede_cliniche WHERE paziente_id = ?",
        (paziente_id,),
    ).fetchone()
    if riga is None:
        return jsonify({"dati": _copia_scheda_vuota(), "aggiornata_il": None})
    dati = _normalizza_scheda(json.loads(riga["dati"]))
    return jsonify({"dati": dati, "aggiornata_il": riga["aggiornata_il"]})


@app.put("/api/clinica/<paziente_id>/scheda")
def salva_scheda_clinica(paziente_id):
    """Crea o aggiorna il quadro clinico (upsert).

    Il corpo della richiesta e' il JSON del quadro clinico. Non
    imponiamo una struttura rigida (le maschere evolveranno), ma deve
    essere un oggetto JSON e non deve contenere campi identificativi.
    """
    dati = request.get_json(silent=True)
    if not isinstance(dati, dict):
        return jsonify({"errore": "atteso un oggetto JSON"}), 400

    # Barriera anti-errore: questi campi appartengono all'anagrafica
    # locale e non devono MAI finire nel database sincronizzabile.
    vietati = {"nome", "cognome", "codice_fiscale", "indirizzo",
               "telefono", "email", "luogo_nascita", "data_nascita"}
    presenti = vietati & set(dati.keys())
    if presenti:
        return jsonify({
            "errore": "campi identificativi non ammessi nei dati clinici: "
                      + ", ".join(sorted(presenti))
        }), 400

    adesso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db = get_clinica()
    # ON CONFLICT = upsert: inserisce la riga se non c'e', altrimenti la
    # aggiorna. sincronizzata_il torna NULL: la scheda e' di nuovo "da inviare".
    db.execute(
        """
        INSERT INTO schede_cliniche (paziente_id, dati, aggiornata_il, sincronizzata_il)
        VALUES (?, ?, ?, NULL)
        ON CONFLICT(paziente_id) DO UPDATE SET
            dati = excluded.dati,
            aggiornata_il = excluded.aggiornata_il,
            sincronizzata_il = NULL
        """,
        (paziente_id, json.dumps(dati, ensure_ascii=False), adesso),
    )
    db.commit()
    return jsonify({"dati": dati, "aggiornata_il": adesso})


# ---------------------------------------------------------------------------
# API Esami Neurofisiologici (ENG Sensitiva, ENG Motoria, EMG ad ago, PEM, PESS)
# ---------------------------------------------------------------------------

NEUROFISIOLOGIA_VUOTA = {
    "eng_sensitiva": [],  # [{nervo, lato, latenza, ampiezza, vc}]
    "eng_motoria": [],    # [{nervo, lato, dl, cmap, vc, f_minima}]
    "emg_ago": [],        # [{muscolo, lato, fa_psw, fasc, muap, reclut}]
    "pem": [],            # [{arto, cort_lat, cort_amp, spin_lat, spin_amp, cmct}]
    "pess": [],           # [{arto, lato, latenze, ampiezza, tcc}]
}


def _normalizza_neurofisiologia(dati):
    base = json.loads(json.dumps(NEUROFISIOLOGIA_VUOTA))
    if isinstance(dati, dict):
        for k in base:
            val = dati.get(k)
            if isinstance(val, list):
                base[k] = val
    return base


def _esame_neuro_da_riga(riga):
    es = dict(riga)
    try:
        es["dati"] = _normalizza_neurofisiologia(json.loads(es["dati"]))
    except Exception:
        es["dati"] = _normalizza_neurofisiologia({})
    return es


@app.get("/api/clinica/<paziente_id>/neurofisiologia")
def elenca_esami_neurofisiologia(paziente_id):
    """Elenca gli esami neurofisiologici strutturati di un paziente."""
    righe = get_clinica().execute(
        """
        SELECT * FROM esami_neurofisiologia
        WHERE paziente_id = ? AND eliminato_il IS NULL
        ORDER BY data_esame DESC, creato_il DESC
        """,
        (paziente_id,),
    ).fetchall()
    return jsonify([_esame_neuro_da_riga(r) for r in righe])


@app.post("/api/clinica/<paziente_id>/neurofisiologia")
def crea_esame_neurofisiologia(paziente_id):
    """Crea un nuovo esame neurofisiologico strutturato per il paziente."""
    corpo = request.get_json(silent=True) or {}
    data_esame = (corpo.get("data_esame") or "").strip() or date.today().isoformat()
    sede_esecuzione = (corpo.get("sede_esecuzione") or "").strip()
    note = (corpo.get("note") or "").strip()
    dati = _normalizza_neurofisiologia(corpo.get("dati"))

    adesso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    esame = {
        "id": str(uuid.uuid4()),
        "paziente_id": paziente_id,
        "data_esame": data_esame,
        "sede_esecuzione": sede_esecuzione,
        "note": note,
        "dati": dati,
        "creato_il": adesso,
        "aggiornato_il": adesso,
    }
    db = get_clinica()
    db.execute(
        """
        INSERT INTO esami_neurofisiologia
            (id, paziente_id, data_esame, sede_esecuzione, note, dati, creato_il, aggiornato_il, sincronizzata_il)
        VALUES (:id, :paziente_id, :data_esame, :sede_esecuzione, :note, :dati_json, :creato_il, :aggiornato_il, NULL)
        """,
        {**esame, "dati_json": json.dumps(dati, ensure_ascii=False)},
    )
    db.commit()
    return jsonify(esame), 201


@app.put("/api/neurofisiologia/<esame_id>")
def aggiorna_esame_neurofisiologia(esame_id):
    """Aggiorna un esame neurofisiologico esistente."""
    corpo = request.get_json(silent=True) or {}
    data_esame = (corpo.get("data_esame") or "").strip()
    if not data_esame:
        return jsonify({"errore": "manca data_esame"}), 400
    sede_esecuzione = (corpo.get("sede_esecuzione") or "").strip()
    note = (corpo.get("note") or "").strip()
    dati = _normalizza_neurofisiologia(corpo.get("dati"))
    adesso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    db = get_clinica()
    cursore = db.execute(
        """
        UPDATE esami_neurofisiologia
        SET data_esame = ?, sede_esecuzione = ?, note = ?, dati = ?, aggiornato_il = ?, sincronizzata_il = NULL
        WHERE id = ? AND eliminato_il IS NULL
        """,
        (data_esame, sede_esecuzione, note, json.dumps(dati, ensure_ascii=False), adesso, esame_id),
    )
    db.commit()
    if cursore.rowcount == 0:
        return jsonify({"errore": "esame neurofisiologico non trovato"}), 404
    riga = db.execute("SELECT * FROM esami_neurofisiologia WHERE id = ?", (esame_id,)).fetchone()
    return jsonify(_esame_neuro_da_riga(riga))


@app.delete("/api/neurofisiologia/<esame_id>")
def elimina_esame_neurofisiologia(esame_id):
    """Soft delete di un esame neurofisiologico."""
    db = get_clinica()
    cursore = db.execute(
        "UPDATE esami_neurofisiologia SET eliminato_il = ? WHERE id = ? AND eliminato_il IS NULL",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"), esame_id),
    )
    db.commit()
    if cursore.rowcount == 0:
        return jsonify({"errore": "esame neurofisiologico non trovato"}), 404
    return jsonify({"eliminato": True})


# ---------------------------------------------------------------------------
# API maschere
# ---------------------------------------------------------------------------
# Le maschere sono file JSON nella cartella maschere/: descrivono sezioni
# e campi dei form delle visite. Modificarle o aggiungerne = modificare o
# aggiungere un file, senza toccare il codice.

def _carica_scala(nome):
    """Legge una definizione di scala per nome da maschere/scale/, o None se non esiste.

    Il nome viene 'ripulito' per impedire accessi a percorsi non autorizzati.
    """
    if not nome or any(c in nome for c in "/\\."):
        return None
    percorso = MASCHERE_PATH / "scale" / f"{nome}.json"
    if not percorso.exists():
        return None
    return json.loads(percorso.read_text(encoding="utf-8"))


def _carica_maschera(nome):
    """Legge una maschera per nome, o None se non esiste.

    Il nome viene 'ripulito' (niente / o \\) per impedire che una
    richiesta furba possa leggere file fuori dalla cartella maschere/.
    Qualora vi siano campi di tipo 'scala', risolve e incorpora la loro definizione.
    """
    if not nome or any(c in nome for c in "/\\."):
        return None
    percorso = MASCHERE_PATH / f"{nome}.json"
    if not percorso.exists():
        return None
    m = json.loads(percorso.read_text(encoding="utf-8"))

    # Scansiona le sezioni ed inserisce le definizioni delle scale per i campi di tipo "scala"
    for sezione in m.get("sezioni", []):
        for campo in sezione.get("campi", []):
            if campo.get("tipo") == "scala" and "scala" in campo:
                def_scala = _carica_scala(campo["scala"])
                if def_scala:
                    campo["definizione"] = def_scala

    return m


@app.get("/api/maschere")
def elenca_maschere():
    """Elenca le maschere disponibili (nome + titolo)."""
    elenco = []
    for percorso in sorted(MASCHERE_PATH.glob("*.json")):
        m = json.loads(percorso.read_text(encoding="utf-8"))
        elenco.append({"nome": m.get("nome", percorso.stem),
                       "titolo": m.get("titolo", percorso.stem)})
    return jsonify(elenco)


@app.get("/api/maschere/<nome>")
def leggi_maschera(nome):
    m = _carica_maschera(nome)
    if m is None:
        return jsonify({"errore": "maschera non trovata"}), 404
    return jsonify(m)


# ---------------------------------------------------------------------------
# API visite
# ---------------------------------------------------------------------------

def _visita_da_riga(riga):
    """Converte una riga del DB nel dizionario che il client si aspetta
    (il campo dati torna da testo JSON a oggetto)."""
    visita = dict(riga)
    visita["dati"] = json.loads(visita["dati"])
    return visita


@app.get("/api/visite")
def elenca_visite():
    """Elenco visite di un paziente, dalla piu' recente."""
    paziente_id = request.args.get("paziente_id", "")
    if not paziente_id:
        return jsonify({"errore": "manca paziente_id"}), 400
    righe = get_clinica().execute(
        """
        SELECT id, tipo, setting, data_visita, maschera, stato, creato_il
        FROM visite
        WHERE paziente_id = ? AND eliminato_il IS NULL
        ORDER BY data_visita DESC, creato_il DESC
        """,
        (paziente_id,),
    ).fetchall()
    return jsonify([dict(r) for r in righe])


@app.post("/api/visite")
def crea_visita():
    """Crea una nuova visita in stato bozza, con dati vuoti."""
    corpo = request.get_json(silent=True) or {}
    paziente_id = (corpo.get("paziente_id") or "").strip()
    tipo = (corpo.get("tipo") or "").strip()
    setting = (corpo.get("setting") or "").strip()
    data_visita = (corpo.get("data_visita") or "").strip() or date.today().isoformat()

    if not paziente_id:
        return jsonify({"errore": "manca paziente_id"}), 400
    if tipo not in ("prima_visita", "controllo"):
        return jsonify({"errore": "tipo deve essere prima_visita o controllo"}), 400
    if setting not in ("ambulatorio", "day_hospital"):
        return jsonify({"errore": "setting deve essere ambulatorio o day_hospital"}), 400

    # La maschera segue il tipo di visita (ma resta un dato della
    # visita: un domani si potra' scegliere una maschera diversa).
    maschera = tipo
    if _carica_maschera(maschera) is None:
        return jsonify({"errore": f"maschera '{maschera}' non trovata"}), 400

    db = get_clinica()
    dati_visita = {}
    if tipo == "controllo":
        # Precompila caricando i dati dall'ultima visita registrata (non eliminata)
        riga_ultima = db.execute(
            """
            SELECT dati FROM visite
            WHERE paziente_id = ? AND eliminato_il IS NULL
            ORDER BY data_visita DESC, creato_il DESC LIMIT 1
            """,
            (paziente_id,),
        ).fetchone()
        if riga_ultima:
            dati_visita = json.loads(riga_ultima["dati"])

    visita = {
        "id": str(uuid.uuid4()),
        "paziente_id": paziente_id,
        "tipo": tipo,
        "setting": setting,
        "data_visita": data_visita,
        "maschera": maschera,
        "dati": dati_visita,
        "stato": "bozza",
        "creato_il": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    db.execute(
        """
        INSERT INTO visite (id, paziente_id, tipo, setting, data_visita,
                            maschera, dati, stato, creato_il)
        VALUES (:id, :paziente_id, :tipo, :setting, :data_visita,
                :maschera, :dati_json, :stato, :creato_il)
        """,
        {**visita, "dati_json": json.dumps(visita["dati"], ensure_ascii=False)},
    )
    db.commit()
    return jsonify(visita), 201


@app.get("/api/visite/<id_visita>")
def leggi_visita(id_visita):
    riga = get_clinica().execute(
        "SELECT * FROM visite WHERE id = ? AND eliminato_il IS NULL",
        (id_visita,),
    ).fetchone()
    if riga is None:
        return jsonify({"errore": "visita non trovata"}), 404
    return jsonify(_visita_da_riga(riga))


@app.put("/api/visite/<id_visita>")
def salva_visita(id_visita):
    """Aggiorna una visita: contenuto (dati), intestazione e stato."""
    corpo = request.get_json(silent=True) or {}
    dati = corpo.get("dati")
    stato = (corpo.get("stato") or "bozza").strip()
    setting = (corpo.get("setting") or "").strip()
    data_visita = (corpo.get("data_visita") or "").strip()

    if not isinstance(dati, dict):
        return jsonify({"errore": "atteso 'dati' come oggetto JSON"}), 400
    if stato not in ("bozza", "completata"):
        return jsonify({"errore": "stato deve essere bozza o completata"}), 400
    if setting not in ("ambulatorio", "day_hospital"):
        return jsonify({"errore": "setting deve essere ambulatorio o day_hospital"}), 400
    if not data_visita:
        return jsonify({"errore": "manca data_visita"}), 400

    db = get_clinica()

    # Preserva metadati speciali come _allegati che iniziano con "_"
    riga_esistente = db.execute("SELECT dati FROM visite WHERE id = ?", (id_visita,)).fetchone()
    if riga_esistente:
        dati_esistenti = json.loads(riga_esistente["dati"])
        for k, v in dati_esistenti.items():
            if k.startswith("_") and k not in dati:
                dati[k] = v

    cursore = db.execute(
        """
        UPDATE visite
        SET dati = ?, stato = ?, setting = ?, data_visita = ?, sincronizzata_il = NULL
        WHERE id = ? AND eliminato_il IS NULL
        """,
        (json.dumps(dati, ensure_ascii=False), stato, setting, data_visita, id_visita),
    )
    db.commit()
    if cursore.rowcount == 0:
        return jsonify({"errore": "visita non trovata"}), 404

    riga = db.execute("SELECT * FROM visite WHERE id = ?", (id_visita,)).fetchone()
    return jsonify(_visita_da_riga(riga))


@app.delete("/api/visite/<id_visita>")
def elimina_visita(id_visita):
    """Soft delete, come per i pazienti."""
    db = get_clinica()
    cursore = db.execute(
        "UPDATE visite SET eliminato_il = ? WHERE id = ? AND eliminato_il IS NULL",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"), id_visita),
    )
    db.commit()
    if cursore.rowcount == 0:
        return jsonify({"errore": "visita non trovata"}), 404
    return jsonify({"eliminata": True})


TEMPLATE_PATH = config.TEMPLATES_WORD_DIR


@app.get("/api/templates")
def elenca_templates():
    """Elenca i template Word (.docx) presenti nella cartella template_lettere/."""
    if not TEMPLATE_PATH.exists():
        TEMPLATE_PATH.mkdir(parents=True, exist_ok=True)
    file_docx = sorted(TEMPLATE_PATH.glob("*.docx"))
    return jsonify([f.name for f in file_docx])


def _ottieni_paziente_locale(paziente_id):
    import app as app_mod
    conn = config.connetti_sqlite(app_mod.DB_PATH)
    try:
        return conn.execute("SELECT * FROM pazienti WHERE id = ?", (paziente_id,)).fetchone()
    finally:
        conn.close()


@app.post("/api/visite/<id_visita>/esporta")
def esporta_visita(id_visita):
    import re
    corpo = request.get_json(silent=True) or {}
    nome_template = corpo.get("template")
    if not nome_template:
        return jsonify({"errore": "manca il nome del template"}), 400

    if any(c in nome_template for c in "/\\"):
        return jsonify({"errore": "nome template non valido"}), 400

    percorso_template = TEMPLATE_PATH / nome_template
    if not percorso_template.exists():
        return jsonify({"errore": "template non trovato"}), 404

    # Leggi visita
    db_clinica = get_clinica()
    riga_visita = db_clinica.execute(
        "SELECT * FROM visite WHERE id = ? AND eliminato_il IS NULL", (id_visita,)
    ).fetchone()
    if riga_visita is None:
        return jsonify({"errore": "visita non trovata"}), 404
    visita = dict(riga_visita)
    visita["dati"] = json.loads(visita["dati"])

    # Leggi paziente
    paziente_id = visita["paziente_id"]
    paziente_riga = _ottieni_paziente_locale(paziente_id)
    if paziente_riga is None:
        return jsonify({"errore": "paziente non trovato in anagrafica"}), 404
    paziente = dict(paziente_riga)

    # Leggi scheda clinica
    riga_scheda = db_clinica.execute(
        "SELECT dati FROM schede_cliniche WHERE paziente_id = ?", (paziente_id,)
    ).fetchone()
    scheda = _normalizza_scheda(json.loads(riga_scheda["dati"])) if riga_scheda else _copia_scheda_vuota()
    scheda["bmi_abituale"] = _calcola_bmi(scheda.get("peso_buona_salute"), scheda.get("altezza_cm"))
    scheda["segni_iniziali_label"] = ", ".join(scheda.get("segni_iniziali") or [])
    fam = scheda.get("familiarita") or {}
    fam_voci = [nome for flag, nome in (("sla", "SLA"), ("demenza", "Demenza/FTD"), ("parkinson", "Parkinson")) if fam.get(flag)]
    scheda["familiarita_label"] = ", ".join(fam_voci) + (f" ({fam.get('note')})" if fam.get("note") else "") if (fam_voci or fam.get("note")) else "Negativa"
    bio = scheda.get("biobanca") or {}
    bio_voci = [nome for flag, nome in (("dna", "DNA"), ("csf", "CSF"), ("siero_plasma", "Siero/Plasma"), ("biopsia", "Biopsia")) if bio.get(flag)]
    scheda["biobanca_label"] = ", ".join(bio_voci) if bio_voci else "Nessun campione"
    sv = scheda.get("stile_vita") or {}
    scheda["esposizioni_label"] = ", ".join(sv.get("esposizioni") or [])

    # Ultimo esame neurofisiologico (opzionale per il template Word)
    riga_neuro = db_clinica.execute(
        """
        SELECT * FROM esami_neurofisiologia
        WHERE paziente_id = ? AND eliminato_il IS NULL
        ORDER BY data_esame DESC, creato_il DESC LIMIT 1
        """,
        (paziente_id,),
    ).fetchone()
    ultimo_neuro = _esame_neuro_da_riga(riga_neuro) if riga_neuro else None

    # Prepariamo un dizionario genetica_context compatibile con i vecchi tag del Word
    gen = scheda.get("genetica", {})
    if isinstance(gen, dict) and "stato_generale" in gen:
        stato_val = gen.get("stato_generale", "non_eseguita")
        lista_geni_ogg = gen.get("geni", [])
        
        # Costruiamo stringhe leggibili
        geni_nomi = ", ".join([x["nome"] for x in lista_geni_ogg])
        
        risultati_list = []
        for x in lista_geni_ogg:
            g_nome = x.get("nome", "")
            if x.get("stato") == "refertato":
                esito = x.get("esito", "negativo")
                mut = x.get("mutazione", "")
                if esito == "mutato":
                    esito_str = f"MUTATO ({mut})" if mut else "MUTATO"
                elif esito == "vus":
                    esito_str = f"VUS ({mut})" if mut else "VUS"
                else:
                    esito_str = "Negativo"
                risultati_list.append(f"{g_nome}: {esito_str}")
            elif x.get("stato") == "in_corso":
                risultati_list.append(f"{g_nome}: In corso")
            else:
                risultati_list.append(f"{g_nome}: Non eseguito")
        
        risultato_val = "; ".join(risultati_list)
        
        # Aggiorniamo scheda per la compatibilità con docxtpl
        scheda["genetica"] = {
            "stato": "Risultati disponibili" if stato_val == "risultati" else ("In corso" if stato_val == "in_corso" else "Non eseguita"),
            "geni": geni_nomi,
            "risultato": risultato_val,
            "stato_generale": stato_val,
            "lista_geni": lista_geni_ogg
        }

    # Carica la definizione della maschera per mappare i titoli e i tipi
    m = _carica_maschera(visita["maschera"])
    if m is None:
        return jsonify({"errore": "maschera della visita non trovata"}), 400

    # Costruisci sezioni per il template
    sezioni_da_esportare = []
    dati_flat = {}
    for sezione in m.get("sezioni", []):
        sezione_id = sezione["id"]
        valori = visita["dati"].get(sezione_id, {})
        dati_flat[sezione_id] = dict(valori)

        testo_sezione = valori.get("testo", "")
        dettagli_campi = []
        for campo in sezione.get("campi", []):
            campo_id = campo["id"]
            if campo.get("tipo") == "scala":
                valori_scala = valori.get(campo_id, {})
                def_scala = campo.get("definizione")
                if def_scala:
                    voci_compilate = []
                    totale_effettivo = 0
                    compilati = 0
                    for voce in def_scala.get("voci", []):
                        val = valori_scala.get(voce["id"])
                        if val is not None:
                            voci_compilate.append(f"{voce['titolo']}: {val}")
                            totale_effettivo += val
                            compilati += 1

                    # Alcune scale (es. MAS) non definiscono un totale: in tal
                    # caso non produciamo alcuna stringa di totale.
                    totale_def = def_scala.get("totale")
                    if totale_def and compilati > 0:
                        totale_str = f"{totale_effettivo}/{totale_def['max']}"
                    else:
                        totale_str = "--"
                    dati_flat[sezione_id][f"{campo_id}_totale"] = totale_str
                    dettagli_campi.append({
                        "id": campo_id,
                        "tipo": "scala",
                        "titolo": def_scala["titolo"],
                        "totale": totale_str,
                        "voci": voci_compilate
                    })
            elif campo_id != "testo":
                val = valori.get(campo_id)
                if val:
                    dettagli_campi.append({
                        "id": campo_id,
                        "tipo": campo.get("tipo"),
                        "titolo": campo.get("etichetta", campo_id),
                        "valore": val
                    })

        sezioni_da_esportare.append({
            "id": sezione_id,
            "titolo": sezione["titolo"],
            "testo": testo_sezione,
            "campi": dettagli_campi
        })

    # Mappa le etichette di tipo e setting per la lettera
    ETICHETTE_TIPO = { "prima_visita": "Prima visita", "controllo": "Controllo" }
    ETICHETTE_SETTING = { "ambulatorio": "Ambulatorio", "day_hospital": "Day hospital" }

    # Recupera i medici dalla visita (se presenti in dati)
    medici_lista = visita["dati"].get("_medici", [])
    if not isinstance(medici_lista, list):
        medici_lista = []
    medici_str = ", ".join(medici_lista)
    
    # Inseriamo i medici anche in dati_flat per compatibilità con i vecchi tag
    dati_flat["_medici"] = medici_lista
    dati_flat["_medici_label"] = medici_str

    # Calcola BMI alla visita se presenti peso visita e altezza in scheda clinica
    if "parametri_clinici" in dati_flat and isinstance(dati_flat["parametri_clinici"], dict):
        dati_flat["parametri_clinici"]["bmi"] = _calcola_bmi(
            dati_flat["parametri_clinici"].get("peso"), scheda.get("altezza_cm")
        )

    visita_context = {
        "tipo": visita["tipo"],
        "tipo_label": ETICHETTE_TIPO.get(visita["tipo"], visita["tipo"]),
        "setting": visita["setting"],
        "setting_label": ETICHETTE_SETTING.get(visita["setting"], visita["setting"]),
        "data_visita": visita["data_visita"],
        "stato": visita["stato"],
        "dati": dati_flat,
        "medici": medici_lista,
        "medici_label": medici_str,
        "_medici": medici_lista
    }

    context = {
        "paziente": paziente,
        "scheda": scheda,
        "visita": visita_context,
        "sezioni": sezioni_da_esportare,
        "neurofisiologia": ultimo_neuro,
    }

    try:
        from docxtpl import DocxTemplate
        from jinja2 import ChainableUndefined, Environment

        # Ambiente Jinja tollerante: un tag che punta a una sezione non
        # presente in QUESTA visita (es. un template scritto per la "prima
        # visita" usato su un "controllo") viene reso come vuoto invece di
        # far fallire l'intera esportazione. ChainableUndefined permette anche
        # le catene tipo {{ visita.dati.sezione_assente.testo }}.
        # autoescape=True protegge l'XML del .docx dai caratteri speciali
        # (&, <, >) che possono comparire in nomi o testi liberi.
        jinja_env = Environment(undefined=ChainableUndefined, autoescape=True)
        doc = DocxTemplate(str(percorso_template))
        doc.render(context, jinja_env)

        # Genera nome file di output e invia direttamente in download HTTP al browser
        cognome_pulito = re.sub(r'[^a-zA-Z0-9_-]', '_', paziente.get("cognome", "SenzaCognome"))
        nome_pulito = re.sub(r'[^a-zA-Z0-9_-]', '_', paziente.get("nome", "SenzaNome"))
        tipo_pulito = re.sub(r'[^a-zA-Z0-9_-]', '_', visita["tipo"])

        nome_file = f"{cognome_pulito}_{nome_pulito}_{visita['data_visita']}_{tipo_pulito}.docx"
        buf = io.BytesIO()
        doc.save(buf)
        buf.seek(0)

        try:
            import auth
            auth.registra_audit("export_word", f"visita_id={id_visita} template={nome_template}")
        except Exception:
            pass

        resp = send_file(
            buf,
            as_attachment=True,
            download_name=nome_file,
            mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        resp.headers["X-Filename"] = nome_file
        return resp
    except Exception as e:
        log.exception("Errore durante la generazione del Word")
        return jsonify({"errore": f"Impossibile compilare il documento: {str(e)}"}), 500


# ---------------------------------------------------------------------------
# API Gestione Frasi Rapide (Step F)
# ---------------------------------------------------------------------------

@app.get("/api/frasi")
def elenca_frasi():
    db = get_clinica()
    righe = db.execute("SELECT id, testo, sezione_id FROM frasi_rapide ORDER BY testo").fetchall()
    return jsonify([dict(r) for r in righe])


@app.post("/api/frasi")
def crea_frase():
    corpo = request.get_json(silent=True) or {}
    testo = (corpo.get("testo") or "").strip()
    sezione_id = (corpo.get("sezione_id") or "generale").strip()
    if not testo:
        return jsonify({"errore": "Il testo della frase non può essere vuoto"}), 400
    id_frase = str(uuid.uuid4())
    db = get_clinica()
    db.execute("INSERT INTO frasi_rapide (id, testo, sezione_id) VALUES (?, ?, ?)", (id_frase, testo, sezione_id))
    db.commit()
    return jsonify({"id": id_frase, "testo": testo, "sezione_id": sezione_id}), 201


@app.put("/api/frasi/<id_frase>")
def aggiorna_frase(id_frase):
    corpo = request.get_json(silent=True) or {}
    testo = (corpo.get("testo") or "").strip()
    sezione_id = (corpo.get("sezione_id") or "generale").strip()
    if not testo:
        return jsonify({"errore": "Il testo della frase non può essere vuoto"}), 400
    db = get_clinica()
    cursore = db.execute("UPDATE frasi_rapide SET testo = ?, sezione_id = ? WHERE id = ?", (testo, sezione_id, id_frase))
    db.commit()
    if cursore.rowcount == 0:
        return jsonify({"errore": "Frase non trovata"}), 404
    return jsonify({"id": id_frase, "testo": testo, "sezione_id": sezione_id})


@app.delete("/api/frasi/<id_frase>")
def elimina_frase(id_frase):
    db = get_clinica()
    cursore = db.execute("DELETE FROM frasi_rapide WHERE id = ?", (id_frase,))
    db.commit()
    if cursore.rowcount == 0:
        return jsonify({"errore": "Frase non trovata"}), 404
    return jsonify({"eliminato": True})


# ---------------------------------------------------------------------------
# API Medici (Fase 3)
# ---------------------------------------------------------------------------

@app.get("/api/medici")
def elenca_medici():
    db = get_clinica()
    righe = db.execute("SELECT id, nome FROM medici ORDER BY nome").fetchall()
    return jsonify([dict(r) for r in righe])


@app.post("/api/medici")
def crea_medico():
    corpo = request.get_json(silent=True) or {}
    nome = (corpo.get("nome") or "").strip()
    if not nome:
        return jsonify({"errore": "Il nome del medico non può essere vuoto"}), 400
    id_medico = str(uuid.uuid4())
    db = get_clinica()
    try:
        db.execute("INSERT INTO medici (id, nome) VALUES (?, ?)", (id_medico, nome))
        db.commit()
    except sqlite3.IntegrityError:
        # Recupera il medico esistente
        esistente = db.execute("SELECT id, nome FROM medici WHERE nome = ?", (nome,)).fetchone()
        if esistente:
            return jsonify(dict(esistente)), 200
        return jsonify({"errore": "Medico già registrato"}), 400
    return jsonify({"id": id_medico, "nome": nome}), 201


# ---------------------------------------------------------------------------
# API Associazioni Scale-Testo (Fase 2)
# ---------------------------------------------------------------------------

@app.get("/api/associazioni")
def elenca_associazioni():
    db = get_clinica()
    righe = db.execute("SELECT scala, voce_id, punteggio, testo FROM associazioni_scale ORDER BY scala, voce_id, punteggio").fetchall()
    return jsonify([dict(r) for r in righe])


@app.put("/api/associazioni")
def salva_associazioni():
    corpo = request.get_json(silent=True) or {}
    associazioni = corpo.get("associazioni", [])
    if not isinstance(associazioni, list):
        return jsonify({"errore": "attesa lista in 'associazioni'"}), 400

    db = get_clinica()
    for assoc in associazioni:
        scala = assoc.get("scala")
        voce_id = assoc.get("voce_id")
        punteggio = assoc.get("punteggio")
        testo = assoc.get("testo", "")
        if scala and voce_id and punteggio is not None:
            try:
                p_val = float(punteggio)
                if p_val.is_integer():
                    p_val = int(p_val)
            except (ValueError, TypeError):
                p_val = punteggio
            db.execute(
                """
                INSERT INTO associazioni_scale (scala, voce_id, punteggio, testo)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(scala, voce_id, punteggio) DO UPDATE SET testo = excluded.testo
                """,
                (scala, voce_id, p_val, testo)
            )
    db.commit()
    return jsonify({"successo": True})


# ---------------------------------------------------------------------------
# API Caricamento/Gestione Template Word (Fase 2)
# ---------------------------------------------------------------------------

@app.post("/api/templates/carica")
def carica_template():
    if 'file' not in request.files:
        return jsonify({"errore": "nessun file inviato"}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({"errore": "nome file vuoto"}), 400
    if not file.filename.endswith(".docx"):
        return jsonify({"errore": "sono ammessi solo file .docx"}), 400

    filename = Path(file.filename).name
    percorso_salvataggio = TEMPLATE_PATH / filename

    if not TEMPLATE_PATH.exists():
        TEMPLATE_PATH.mkdir(exist_ok=True)

    file.save(str(percorso_salvataggio))
    return jsonify({"successo": True, "file": filename})


@app.get("/api/templates/<nome_file>")
def scarica_template(nome_file):
    """Scarica un template Word (.docx) direttamente dal browser."""
    nome_sicuro = Path(nome_file).name
    if not nome_sicuro.lower().endswith(".docx"):
        return jsonify({"errore": "file non valido"}), 400
    percorso = TEMPLATE_PATH / nome_sicuro
    if not percorso.exists():
        return jsonify({"errore": "template non trovato"}), 404
    return send_file(
        io.BytesIO(percorso.read_bytes()),
        as_attachment=True,
        download_name=nome_sicuro,
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


@app.delete("/api/templates/<nome_file>")
def elimina_template(nome_file):
    """Elimina un template Word (.docx) dal server."""
    nome_sicuro = Path(nome_file).name
    if not nome_sicuro.lower().endswith(".docx"):
        return jsonify({"errore": "file non valido"}), 400
    percorso = TEMPLATE_PATH / nome_sicuro
    if not percorso.exists():
        return jsonify({"errore": "template non trovato"}), 404
    percorso.unlink()
    try:
        import auth
        auth.registra_audit("elimina_template", nome_sicuro)
    except Exception:
        pass
    return jsonify({"eliminato": True})


@app.post("/api/templates/genera-modello")
def genera_modello_riferimento():
    from docx import Document
    try:
        if not TEMPLATE_PATH.exists():
            TEMPLATE_PATH.mkdir(exist_ok=True)
            
        doc = Document()
        doc.add_heading("Modello di Riferimento — Tag per Template Word", level=1)
        doc.add_paragraph(
            "Questo documento elenca tutti i segnaposto (tag) supportati dall'applicazione "
            "per l'esportazione automatica in formato Word. Puoi copiare e incollare questi tag "
            "all'interno del tuo template .docx personalizzato."
        )
        
        doc.add_heading("1. Dati Anagrafici del Paziente", level=2)
        p_paz = doc.add_paragraph()
        p_paz.add_run("{{ paziente.nome }}").bold = True
        p_paz.add_run(" : Nome del paziente\n")
        p_paz.add_run("{{ paziente.cognome }}").bold = True
        p_paz.add_run(" : Cognome del paziente\n")
        p_paz.add_run("{{ paziente.data_nascita }}").bold = True
        p_paz.add_run(" : Data di nascita\n")
        p_paz.add_run("{{ paziente.sesso }}").bold = True
        p_paz.add_run(" : Sesso (M/F)\n")
        p_paz.add_run("{{ paziente.codice_fiscale }}").bold = True
        p_paz.add_run(" : Codice fiscale (se compilato)\n")
        p_paz.add_run("{{ paziente.luogo_nascita }}").bold = True
        p_paz.add_run(" : Luogo di nascita\n")
        p_paz.add_run("{{ paziente.indirizzo }}").bold = True
        p_paz.add_run(" : Indirizzo\n")
        p_paz.add_run("{{ paziente.telefono }}").bold = True
        p_paz.add_run(" : Numero di telefono\n")
        p_paz.add_run("{{ paziente.email }}").bold = True
        p_paz.add_run(" : Email\n")
        p_paz.add_run("{{ paziente.consenso }}").bold = True
        p_paz.add_run(" : Consenso ricerca/registro (si/no)\n")
        p_paz.add_run("{{ paziente.data_consenso }}").bold = True
        p_paz.add_run(" : Data consenso")

        doc.add_heading("2. Dati della Visita", level=2)
        p_vis = doc.add_paragraph()
        p_vis.add_run("{{ visita.tipo_label }}").bold = True
        p_vis.add_run(" : Tipo di visita (es. Prima visita, Controllo)\n")
        p_vis.add_run("{{ visita.setting_label }}").bold = True
        p_vis.add_run(" : Setting (es. Ambulatorio, Day hospital)\n")
        p_vis.add_run("{{ visita.data_visita }}").bold = True
        p_vis.add_run(" : Data della visita\n")
        p_vis.add_run("{{ visita.stato }}").bold = True
        p_vis.add_run(" : Stato della visita (bozza, completata)")

        doc.add_heading("3. Scheda Clinica (Generale)", level=2)
        p_sch = doc.add_paragraph()
        p_sch.add_run("{{ scheda.diagnosi }}").bold = True
        p_sch.add_run(" : Diagnosi principale\n")
        p_sch.add_run("{{ scheda.criterio_diagnostico }}").bold = True
        p_sch.add_run(" : Criterio diagnostico (El Escorial / Gold Coast)\n")
        p_sch.add_run("{{ scheda.data_esordio }}").bold = True
        p_sch.add_run(" : Data di esordio dei sintomi\n")
        p_sch.add_run("{{ scheda.sede_esordio }}").bold = True
        p_sch.add_run(" : Sede d'esordio (bulbare, spinale, ecc.)\n")
        p_sch.add_run("{{ scheda.lato_esordio }}").bold = True
        p_sch.add_run(" : Lato d'esordio (DX/SX/Bilaterale)\n")
        p_sch.add_run("{{ scheda.segni_iniziali_label }}").bold = True
        p_sch.add_run(" : Segni iniziali\n")
        p_sch.add_run("{{ scheda.altezza_cm }}").bold = True
        p_sch.add_run(" : Altezza (cm)\n")
        p_sch.add_run("{{ scheda.bmi_abituale }}").bold = True
        p_sch.add_run(" : BMI abituale (calcolato)\n")
        p_sch.add_run("{{ scheda.anni_istruzione }}").bold = True
        p_sch.add_run(" : Anni di istruzione (scolarità)\n")
        p_sch.add_run("{{ scheda.data_niv }}").bold = True
        p_sch.add_run(" : Data inizio NIV\n")
        p_sch.add_run("{{ scheda.familiarita_label }}").bold = True
        p_sch.add_run(" : Familiarità (SLA/Demenza/Parkinson)\n")
        p_sch.add_run("{{ scheda.biobanca_label }}").bold = True
        p_sch.add_run(" : Campioni in biobanca\n")
        p_sch.add_run("{{ scheda.stato_paziente.stato }}").bold = True
        p_sch.add_run(" : Stato del paziente")

        doc.add_heading("4. Campi e Scale Specifiche delle Sezioni", level=2)
        doc.add_paragraph(
            "I testi liberi di ogni sezione e i totali delle scale sono accessibili tramite il "
            "loro ID specifico (es. nome_sezione.testo o nome_sezione.nome_scala_totale):"
        )
        p_spe = doc.add_paragraph()
        p_spe.add_run("{{ visita.dati.anamnesi_patologica_remota.testo }}").bold = True
        p_spe.add_run(" : Testo dell'anamnesi patologica remota\n")
        p_spe.add_run("{{ visita.dati.anamnesi_fisiologica.testo }}").bold = True
        p_spe.add_run(" : Testo dell'anamnesi fisiologica\n")
        p_spe.add_run("{{ visita.dati.anamnesi_familiare.testo }}").bold = True
        p_spe.add_run(" : Testo dell'anamnesi familiare\n")
        p_spe.add_run("{{ visita.dati.terapia_domiciliare.testo }}").bold = True
        p_spe.add_run(" : Testo della terapia domiciliare\n")
        p_spe.add_run("{{ visita.dati.anamnesi_neurologica.testo }}").bold = True
        p_spe.add_run(" : Testo dell'anamnesi neurologica\n")
        p_spe.add_run("{{ visita.dati.raccordo_anamnestico.testo }}").bold = True
        p_spe.add_run(" : Testo libero del raccordo anamnestico\n")
        p_spe.add_run("{{ visita.dati.raccordo_anamnestico.alsfrs_totale }}").bold = True
        p_spe.add_run(" : Punteggio totale della scala ALSFRS-R (es. 42/48)\n")
        p_spe.add_run("{{ visita.dati.esame_obiettivo.testo }}").bold = True
        p_spe.add_run(" : Testo dell'esame obiettivo neurologico\n")
        p_spe.add_run("{{ visita.dati.esame_obiettivo.mmt_totale }}").bold = True
        p_spe.add_run(" : Punteggio totale della scala MMT (es. 55/60)\n")
        p_spe.add_run("{{ visita.dati.esame_obiettivo.pumns_totale }}").bold = True
        p_spe.add_run(" : Punteggio totale della scala PUMNS (es. 12/32)\n")
        p_spe.add_run("{{ visita.dati.consigli_prescrizioni.testo }}").bold = True
        p_spe.add_run(" : Testo di consigli e prescrizioni")

        doc.add_heading("5. Cicli Dinamici (Avanzato)", level=2)
        doc.add_paragraph(
            "Invece di richiamare i campi singolarmente, puoi scorrere tutte le sezioni "
            "e i campi compilati in modo automatico usando i costrutti di ciclo:"
        )
        p_loop = doc.add_paragraph()
        p_loop.add_run("{% for s in sezioni %}\n").bold = True
        p_loop.add_run("  Sezione: ").italic = True
        p_loop.add_run("{{ s.titolo }}").bold = True
        p_loop.add_run(" \n  Testo libero: ").italic = True
        p_loop.add_run("{{ s.testo }}").bold = True
        p_loop.add_run("\n  {% for c in s.campi %}\n").bold = True
        p_loop.add_run("    - ").italic = True
        p_loop.add_run("{{ c.titolo }}").bold = True
        p_loop.add_run(": ").italic = True
        p_loop.add_run("{{ c.valore }}").bold = True
        p_loop.add_run(" {{ c.totale }}").bold = True
        p_loop.add_run("\n  {% endfor %}\n").bold = True
        p_loop.add_run("{% endfor %}").bold = True

        buf = io.BytesIO()
        doc.save(buf)
        buf.seek(0)
        return send_file(
            buf,
            as_attachment=True,
            download_name="modello_riferimento.docx",
            mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
    except Exception as e:
        log.exception("Errore durante la generazione del modello di riferimento")
        return jsonify({"errore": f"Impossibile generare il modello di riferimento: {str(e)}"}), 500


# ---------------------------------------------------------------------------
# API Dati Longitudinali (Fase 2)
# ---------------------------------------------------------------------------

@app.get("/api/clinica/<paziente_id>/andamento")
def andamento_clinico(paziente_id):
    """Restituisce le visite cronologiche di un paziente con i totali delle scale per disegnare i grafici."""
    db = get_clinica()
    riga_scheda = db.execute(
        "SELECT dati FROM schede_cliniche WHERE paziente_id = ?",
        (paziente_id,)
    ).fetchone()
    altezza_cm = None
    if riga_scheda:
        try:
            altezza_cm = json.loads(riga_scheda["dati"]).get("altezza_cm")
        except Exception:
            altezza_cm = None

    righe = db.execute(
        """
        SELECT id, tipo, setting, data_visita, dati FROM visite
        WHERE paziente_id = ? AND eliminato_il IS NULL
        ORDER BY data_visita ASC, creato_il ASC
        """,
        (paziente_id,)
    ).fetchall()

    andamento = []
    for r in righe:
        dati_visita = json.loads(r["dati"])
        data_visita = r["data_visita"]

        tot_alsfrs = None
        tot_mmt = None
        tot_pumns = None
        tot_plsfrs = None
        tot_sara = None
        tot_sprs = None
        
        peso = None
        fvc = None
        fvc_data = None

        # Scansiona le sezioni della visita per trovare le scale e i parametri clinici
        for sezione_id, campi_valori in dati_visita.items():
            if not isinstance(campi_valori, dict):
                continue
            
            # Parametri clinici (Fase 3)
            if sezione_id == "parametri_clinici":
                if "peso" in campi_valori and campi_valori["peso"] != "":
                    try:
                        peso = float(campi_valori["peso"])
                    except ValueError:
                        pass
                if "fvc" in campi_valori and campi_valori["fvc"] != "":
                    try:
                        fvc = float(campi_valori["fvc"])
                    except ValueError:
                        pass
                if "data_esame_fvc" in campi_valori and campi_valori["data_esame_fvc"] != "":
                    fvc_data = campi_valori["data_esame_fvc"]
            
            # ALSFRS
            if "alsfrs" in campi_valori and isinstance(campi_valori["alsfrs"], dict):
                val_alsfrs = campi_valori["alsfrs"]
                tot_alsfrs = sum(val_alsfrs.values()) if val_alsfrs else 0
            # MMT
            if "mmt" in campi_valori and isinstance(campi_valori["mmt"], dict):
                val_mmt = campi_valori["mmt"]
                tot_mmt = sum(val_mmt.values()) if val_mmt else 0
            # PUMNS
            if "pumns" in campi_valori and isinstance(campi_valori["pumns"], dict):
                val_pumns = campi_valori["pumns"]
                tot_pumns = sum(val_pumns.values()) if val_pumns else 0
            # PLSFRS (Fase 3)
            if "plsfrs" in campi_valori and isinstance(campi_valori["plsfrs"], dict):
                val_plsfrs = campi_valori["plsfrs"]
                tot_plsfrs = sum(val_plsfrs.values()) if val_plsfrs else 0
            # SARA (Fase 3)
            if "sara" in campi_valori and isinstance(campi_valori["sara"], dict):
                val_sara = campi_valori["sara"]
                singleItems = ["gait", "stance", "sitting", "speech"]
                bilateralItems = [
                    ["finger_chase_sx", "finger_chase_dx"],
                    ["nose_finger_sx", "nose_finger_dx"],
                    ["hand_movements_sx", "hand_movements_dx"],
                    ["heel_shin_sx", "heel_shin_dx"]
                ]
                tot_sara = 0
                for itemId in singleItems:
                    if itemId in val_sara and val_sara[itemId] != "":
                        tot_sara += float(val_sara[itemId])
                for [leftId, rightId] in bilateralItems:
                    vals = []
                    if leftId in val_sara and val_sara[leftId] != "":
                        vals.append(float(val_sara[leftId]))
                    if rightId in val_sara and val_sara[rightId] != "":
                        vals.append(float(val_sara[rightId]))
                    if vals:
                        tot_sara += sum(vals) / len(vals)
            # SPRS (Fase 3)
            if "sprs" in campi_valori and isinstance(campi_valori["sprs"], dict):
                val_sprs = campi_valori["sprs"]
                tot_sprs = sum(val_sprs.values()) if val_sprs else 0

        bmi_visita = _calcola_bmi(peso, altezza_cm)
        andamento.append({
            "id": r["id"],
            "data": data_visita,
            "tipo": r["tipo"],
            "alsfrs_r": tot_alsfrs,
            "mmt": tot_mmt,
            "pumns": tot_pumns,
            "plsfrs": tot_plsfrs,
            "sara": tot_sara,
            "sprs": tot_sprs,
            "peso": peso,
            "bmi": bmi_visita if bmi_visita != "" else None,
            "fvc": fvc,
            "fvc_data": fvc_data
        })

    return jsonify(andamento)


# ---------------------------------------------------------------------------
# API Allegati PDF (Fase 2)
# ---------------------------------------------------------------------------

ALLEGATI_PATH = config.ALLEGATI_DIR


@app.post("/api/visite/<id_visita>/allegati")
def carica_allegato_pdf(id_visita):
    if 'file' not in request.files:
        return jsonify({"errore": "nessun file inviato"}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({"errore": "nome file vuoto"}), 400
    if not file.filename.lower().endswith(".pdf"):
        return jsonify({"errore": "sono ammessi solo file PDF"}), 400

    filename = Path(file.filename).name
    cartella_visita = ALLEGATI_PATH / id_visita
    cartella_visita.mkdir(exist_ok=True, parents=True)
    percorso_file = cartella_visita / filename
    file.save(str(percorso_file))

    db = get_clinica()
    riga = db.execute("SELECT dati FROM visite WHERE id = ?", (id_visita,)).fetchone()
    if not riga:
        return jsonify({"errore": "visita non trovata"}), 404

    dati = json.loads(riga["dati"])
    if "_allegati" not in dati:
        dati["_allegati"] = []
    if filename not in dati["_allegati"]:
        dati["_allegati"].append(filename)

    db.execute("UPDATE visite SET dati = ? WHERE id = ?", (json.dumps(dati, ensure_ascii=False), id_visita))
    db.commit()

    return jsonify({"successo": True, "file": filename})


@app.get("/api/visite/<id_visita>/allegati/<path:filename>")
def servi_allegato_pdf(id_visita, filename):
    """Apre inline in nuova scheda del browser (o scarica con ?download=1) un allegato PDF."""
    nome_sicuro = Path(filename).name
    percorso_file = ALLEGATI_PATH / id_visita / nome_sicuro
    if not percorso_file.exists():
        return jsonify({"errore": "file non trovato"}), 404
    scarica = request.args.get("download", "0").lower() in ("1", "true", "si")
    return send_file(
        io.BytesIO(percorso_file.read_bytes()),
        mimetype="application/pdf",
        as_attachment=scarica,
        download_name=nome_sicuro,
    )


@app.delete("/api/visite/<id_visita>/allegati/<path:filename>")
def elimina_allegato_pdf(id_visita, filename):
    """Rimuove un allegato PDF dalla visita."""
    nome_sicuro = Path(filename).name
    db = get_clinica()
    riga = db.execute("SELECT dati FROM visite WHERE id = ?", (id_visita,)).fetchone()
    if not riga:
        return jsonify({"errore": "visita non trovata"}), 404

    dati = json.loads(riga["dati"])
    allegati = dati.get("_allegati", [])
    if nome_sicuro in allegati:
        allegati.remove(nome_sicuro)
        dati["_allegati"] = allegati
        db.execute("UPDATE visite SET dati = ? WHERE id = ?", (json.dumps(dati, ensure_ascii=False), id_visita))
        db.commit()

    percorso_file = ALLEGATI_PATH / id_visita / nome_sicuro
    if percorso_file.exists():
        percorso_file.unlink()
    return jsonify({"eliminato": True})


def _somma_sicura(valori):
    """Calcola la somma dei valori in un dizionario in modo sicuro, ignorando None, stringhe vuote o non numeriche."""
    if not valori or not isinstance(valori, dict):
        return ""
    tot = 0
    ha_valori = False
    for v in valori.values():
        if v is not None and v != "":
            try:
                tot += float(v)
                ha_valori = True
            except (ValueError, TypeError):
                pass
    if ha_valori:
        return int(tot) if tot.is_integer() else tot
    return ""


def genera_dati_csv(tipo, anonimizza):
    """Interroga i database locali e genera una stringa contenente il file CSV compilato.
    
    Nota: questa funzione apre le proprie connessioni SQLite dirette
    anziché usare get_clinica(), perché può essere chiamata anche dal
    thread pywebview dove il contesto Flask (g) non è disponibile.
    """
    conn_clinica = config.connetti_sqlite(CLINICA_PATH)
    db_clinica = conn_clinica
    
    # 1. Carica le schede cliniche
    righe_schede = db_clinica.execute("SELECT paziente_id, dati FROM schede_cliniche").fetchall()
    schede_dict = {}
    for r in righe_schede:
        try:
            schede_dict[r["paziente_id"]] = json.loads(r["dati"])
        except Exception:
            schede_dict[r["paziente_id"]] = {}
            
    # 2. Carica le visite
    righe_visite = db_clinica.execute(
        """
        SELECT id, paziente_id, tipo, setting, data_visita, maschera, dati, stato, creato_il 
        FROM visite 
        WHERE eliminato_il IS NULL 
        ORDER BY data_visita ASC, creato_il ASC
        """
    ).fetchall()
    
    # 3. Carica i dati anagrafici dal database anagrafica
    # Nota privacy: in modalita' anonimizzata leggiamo SOLO sesso e consenso (non identificativi)
    anagrafica_dict = {}
    import app as app_mod
    DB_ANAGRAFICA_PATH = Path(app_mod.DB_PATH)
    if DB_ANAGRAFICA_PATH.exists():
        try:
            conn_anag = sqlite3.connect(str(DB_ANAGRAFICA_PATH))
            conn_anag.row_factory = sqlite3.Row
            cur_anag = conn_anag.cursor()
            colonne_anag = {r[1] for r in cur_anag.execute("PRAGMA table_info(pazienti)")}
            sel_sesso = "sesso" if "sesso" in colonne_anag else "NULL AS sesso"
            sel_cons = "consenso" if "consenso" in colonne_anag else "NULL AS consenso"
            sel_data_cons = "data_consenso" if "data_consenso" in colonne_anag else "NULL AS data_consenso"
            righe_paz = cur_anag.execute(
                f"""
                SELECT id, nome, cognome, data_nascita, {sel_sesso}, codice_fiscale,
                       luogo_nascita, indirizzo, telefono, email, {sel_cons}, {sel_data_cons}
                FROM pazienti
                WHERE eliminato_il IS NULL
                """
            ).fetchall()
            for rp in righe_paz:
                anagrafica_dict[rp["id"]] = dict(rp)
            conn_anag.close()
        except Exception:
            log.exception("Errore nella lettura di anagrafica.db per export CSV")
    
    output = io.StringIO()
    writer = csv.writer(output, delimiter=';')
    
    if tipo == "pazienti":
        # Esporta un rigo per paziente
        headers = []
        if not anonimizza:
            headers += ["Nome", "Cognome", "Sesso", "Codice Fiscale", "Data Nascita", "Luogo Nascita", "Indirizzo", "Telefono", "Email", "Consenso Ricerca", "Data Consenso"]
        else:
            headers += ["ID Paziente (Pseudonimo)", "Sesso", "Consenso Ricerca"]
            
        headers += [
            "Diagnosi", "Criterio Diagnostico", "Data Esordio", "Sede Esordio", "Lato Esordio", "Segni Iniziali",
            "Data Diagnosi", "Data NIV", "Data PEG", "Data Tracheostomia",
            "Altezza (cm)", "Peso Buona Salute (kg)", "BMI Abituale", "Anni Istruzione",
            "Riluzolo", "Data Riluzolo", "Altre Terapie Specifiche",
            "Stato Paziente", "Data Decesso", "Note Stato",
            "Familiarità SLA", "Familiarità Demenza", "Familiarità Parkinson", "Note Familiarità",
            "Biobanca (DNA/CSF/Siero/Biopsia)",
            "Professione", "Esposizioni", "Fumo", "Pack-Years", "Alcol", "Sport Intenso", "Note Sport", "Traumi Maggiori", "Note Traumi",
            "Genetica (Stato Generale)", "Genetica (Dettagli)"
        ]
        writer.writerow(headers)
        
        # Unione degli ID dei pazienti
        pazienti_ids = set(anagrafica_dict.keys()) | set(schede_dict.keys()) | set([v["paziente_id"] for v in righe_visite])
        
        for pid in sorted(pazienti_ids):
            row = []
            paz = anagrafica_dict.get(pid, {})
            if not anonimizza:
                row += [
                    paz.get("nome", ""),
                    paz.get("cognome", ""),
                    paz.get("sesso") or "",
                    paz.get("codice_fiscale") or "",
                    paz.get("data_nascita", ""),
                    paz.get("luogo_nascita") or "",
                    paz.get("indirizzo") or "",
                    paz.get("telefono") or "",
                    paz.get("email") or "",
                    paz.get("consenso") or "",
                    paz.get("data_consenso") or ""
                ]
            else:
                row += [pid, paz.get("sesso") or "", paz.get("consenso") or ""]
                
            sch = _normalizza_scheda(dict(schede_dict.get(pid, {})))
            gen_data = sch.get("genetica", {})
            gen_stato = gen_data.get("stato_generale", "")
            
            geni_list = []
            for g in gen_data.get("geni", []):
                esito = g.get("esito", "")
                mut = g.get("mutazione", "")
                if esito == "mutato":
                    esito_str = f"MUTATO ({mut})" if mut else "MUTATO"
                elif esito == "vus":
                    esito_str = f"VUS ({mut})" if mut else "VUS"
                elif esito == "negativo":
                    esito_str = "Negativo"
                else:
                    esito_str = g.get("stato", "")
                geni_list.append(f"{g.get('nome')}: {esito_str}")
            gen_details = "; ".join(geni_list)

            bmi_ab = _calcola_bmi(sch.get("peso_buona_salute"), sch.get("altezza_cm"))
            ter = sch.get("terapie_specifiche", {})
            stp = sch.get("stato_paziente", {})
            fam = sch.get("familiarita", {})
            bio = sch.get("biobanca", {})
            bio_voci = [n for k, n in (("dna", "DNA"), ("csf", "CSF"), ("siero_plasma", "Siero/Plasma"), ("biopsia", "Biopsia")) if bio.get(k)]
            sv = sch.get("stile_vita", {})
            
            row += [
                sch.get("diagnosi", ""),
                sch.get("criterio_diagnostico", ""),
                sch.get("data_esordio", ""),
                sch.get("sede_esordio", ""),
                sch.get("lato_esordio", ""),
                ", ".join(sch.get("segni_iniziali") or []),
                sch.get("data_diagnosi", ""),
                sch.get("data_niv", ""),
                sch.get("data_peg", ""),
                sch.get("data_tracheostomia", ""),
                sch.get("altezza_cm", ""),
                sch.get("peso_buona_salute", ""),
                bmi_ab,
                sch.get("anni_istruzione", ""),
                ter.get("riluzolo", ""),
                ter.get("data_riluzolo", ""),
                ter.get("altre", ""),
                stp.get("stato", ""),
                stp.get("data_decesso", ""),
                stp.get("note", ""),
                "Sì" if fam.get("sla") else "No",
                "Sì" if fam.get("demenza") else "No",
                "Sì" if fam.get("parkinson") else "No",
                fam.get("note", ""),
                ", ".join(bio_voci),
                sv.get("professione", ""),
                ", ".join(sv.get("esposizioni") or []),
                sv.get("fumo", ""),
                sv.get("pack_years", ""),
                sv.get("alcol", ""),
                sv.get("sport_intenso", ""),
                sv.get("sport_note", ""),
                sv.get("traumi_maggiori", ""),
                sv.get("traumi_note", ""),
                gen_stato,
                gen_details
            ]
            writer.writerow(row)

    elif tipo == "neurofisiologia":
        # Esporta una riga per ciascun elemento/muscolo/nervo/arto registrato negli esami neurofisiologici
        headers = []
        if not anonimizza:
            headers += ["Nome", "Cognome", "Codice Fiscale", "Data Nascita"]
        else:
            headers += ["ID Paziente (Pseudonimo)"]
        headers += [
            "Data Esame", "Sede Esecuzione", "Modulo",
            "Nervo/Muscolo/Arto", "Lato",
            "Parametro 1 (Lat / DL / FA-PSW / Cort Lat / Latenze)",
            "Parametro 2 (Amp / CMAP / Fasc / Cort Amp / Ampiezza)",
            "Parametro 3 (VC / MUAP / Spin Lat / TCC)",
            "Parametro 4 (F minima / Reclut / Spin Amp)",
            "Parametro 5 (CMCT)",
            "Note Esame"
        ]
        writer.writerow(headers)

        righe_neuro = db_clinica.execute(
            """
            SELECT * FROM esami_neurofisiologia
            WHERE eliminato_il IS NULL
            ORDER BY data_esame ASC, creato_il ASC
            """
        ).fetchall()

        for rn in righe_neuro:
            pid = rn["paziente_id"]
            paz = anagrafica_dict.get(pid, {})
            if not anonimizza:
                prefix = [paz.get("nome", ""), paz.get("cognome", ""), paz.get("codice_fiscale") or "", paz.get("data_nascita", "")]
            else:
                prefix = [pid]

            esame = _esame_neuro_da_riga(rn)
            d_n = esame["dati"]
            comune = [esame["data_esame"], esame.get("sede_esecuzione") or ""]
            note_es = esame.get("note") or ""

            for r in d_n.get("eng_sensitiva", []):
                writer.writerow(prefix + comune + ["ENG Sensitiva", r.get("nervo", ""), r.get("lato", ""), r.get("latenza", ""), r.get("ampiezza", ""), r.get("vc", ""), "", "", note_es])
            for r in d_n.get("eng_motoria", []):
                writer.writerow(prefix + comune + ["ENG Motoria", r.get("nervo", ""), r.get("lato", ""), r.get("dl", ""), r.get("cmap", ""), r.get("vc", ""), r.get("f_minima", ""), "", note_es])
            for r in d_n.get("emg_ago", []):
                writer.writerow(prefix + comune + ["EMG ad ago", r.get("muscolo", ""), r.get("lato", ""), r.get("fa_psw", ""), r.get("fasc", ""), r.get("muap", ""), r.get("reclut", ""), "", note_es])
            for r in d_n.get("pem", []):
                writer.writerow(prefix + comune + ["Stimolazione magnetica (PEM)", r.get("arto", ""), "", r.get("cort_lat", ""), r.get("cort_amp", ""), r.get("spin_lat", ""), r.get("spin_amp", ""), r.get("cmct", ""), note_es])
            for r in d_n.get("pess", []):
                writer.writerow(prefix + comune + ["PESS", r.get("arto", ""), r.get("lato", ""), r.get("latenze", ""), r.get("ampiezza", ""), r.get("tcc", ""), "", "", note_es])
            
    else:
        # Esporta un rigo per ciascuna visita (storico visite)
        headers = []
        if not anonimizza:
            headers += ["Nome", "Cognome", "Sesso", "Codice Fiscale", "Data Nascita"]
        else:
            headers += ["ID Paziente (Pseudonimo)", "Sesso"]
            
        headers += [
            "Data Visita", "Tipo Visita", "Setting", "Stato Visita", "Medici",
            "Peso Visita (kg)", "BMI Visita", "FVC (%)", "FVC (L)", "Data Esame FVC",
            "ALSFRS-R Totale", "MMT Totale", "PUMNS Totale", "PLS-FRS Totale", "SARA Totale", "SPRS Totale", 
            "MAS Sup DX", "MAS Sup SX", "MAS Inf DX", "MAS Inf SX"
        ]
        writer.writerow(headers)
        
        for rv in righe_visite:
            pid = rv["paziente_id"]
            try:
                dati_v = json.loads(rv["dati"]) if rv["dati"] else {}
            except Exception:
                dati_v = {}
            if not isinstance(dati_v, dict):
                dati_v = {}
            
            # Parametri clinici
            peso_val = ""
            fvc_val = ""
            fvc_litri_val = ""
            data_fvc_val = ""
            
            param = dati_v.get("parametri_clinici", {})
            if param and isinstance(param, dict):
                peso_val = param.get("peso", "")
                fvc_val = param.get("fvc", "")
                fvc_litri_val = param.get("fvc_litri", "")
                data_fvc_val = param.get("data_esame_fvc", "")

            sch_paz = schede_dict.get(pid, {})
            bmi_visita_val = _calcola_bmi(peso_val, sch_paz.get("altezza_cm"))
                
            # ALSFRS-R
            als_v = dati_v.get("raccordo_anamnestico", {}).get("alsfrs", {}) if isinstance(dati_v.get("raccordo_anamnestico"), dict) else {}
            tot_alsfrs = _somma_sicura(als_v)
            
            # MMT
            mmt_v = dati_v.get("esame_obiettivo", {}).get("mmt", {}) if isinstance(dati_v.get("esame_obiettivo"), dict) else {}
            tot_mmt = _somma_sicura(mmt_v)
            
            # PUMNS
            pum_v = dati_v.get("esame_obiettivo", {}).get("pumns", {}) if isinstance(dati_v.get("esame_obiettivo"), dict) else {}
            tot_pumns = _somma_sicura(pum_v)
            
            # PLSFRS
            pls_v = dati_v.get("raccordo_anamnestico", {}).get("plsfrs", {}) if isinstance(dati_v.get("raccordo_anamnestico"), dict) else {}
            tot_plsfrs = _somma_sicura(pls_v)
            
            # SARA
            sara_v = dati_v.get("esame_obiettivo", {}).get("sara", {}) if isinstance(dati_v.get("esame_obiettivo"), dict) else {}
            tot_sara = ""
            if sara_v and isinstance(sara_v, dict):
                tot_sara = 0
                for v_id in ["gait", "stance", "sitting", "speech"]:
                    if v_id in sara_v and sara_v[v_id] != "":
                        try:
                            tot_sara += float(sara_v[v_id])
                        except (ValueError, TypeError):
                            pass
                # Bilaterali
                for v_base in ["finger_chase", "nose_finger", "hand_movements", "heel_shin"]:
                    val_l = sara_v.get(f"{v_base}_sx")
                    val_r = sara_v.get(f"{v_base}_dx")
                    vals = []
                    if val_l is not None and val_l != "":
                        try:
                            vals.append(float(val_l))
                        except (ValueError, TypeError):
                            pass
                    if val_r is not None and val_r != "":
                        try:
                            vals.append(float(val_r))
                        except (ValueError, TypeError):
                            pass
                    if vals:
                        tot_sara += sum(vals) / len(vals)
            
            # SPRS
            sprs_v = dati_v.get("esame_obiettivo", {}).get("sprs", {}) if isinstance(dati_v.get("esame_obiettivo"), dict) else {}
            tot_sprs = _somma_sicura(sprs_v)
            
            # MAS
            mas_v = dati_v.get("esame_obiettivo", {}).get("mas", {}) if isinstance(dati_v.get("esame_obiettivo"), dict) else {}
            mas_sup_dx = mas_v.get("arto_sup_dx", "")
            mas_sup_sx = mas_v.get("arto_sup_sx", "")
            mas_inf_dx = mas_v.get("arto_inf_dx", "")
            mas_inf_sx = mas_v.get("arto_inf_sx", "")
            
            medici_list = dati_v.get("_medici", [])
            if not isinstance(medici_list, list):
                medici_list = []
            medici_str = ", ".join(medici_list)

            row = [
                rv["data_visita"],
                "Prima Visita" if rv["tipo"] == "prima_visita" else "Controllo",
                "Ambulatorio" if rv["setting"] == "ambulatorio" else "Day hospital",
                rv["stato"],
                medici_str,
                peso_val,
                bmi_visita_val,
                fvc_val,
                fvc_litri_val,
                data_fvc_val,
                tot_alsfrs,
                tot_mmt,
                tot_pumns,
                tot_plsfrs,
                tot_sara,
                tot_sprs,
                mas_sup_dx,
                mas_sup_sx,
                mas_inf_dx,
                mas_inf_sx
            ]
            
            paz = anagrafica_dict.get(pid, {})
            if not anonimizza:
                prefix = [
                    paz.get("nome", ""),
                    paz.get("cognome", ""),
                    paz.get("sesso") or "",
                    paz.get("codice_fiscale") or "",
                    paz.get("data_nascita", "")
                ]
            else:
                prefix = [pid, paz.get("sesso") or ""]
                
            writer.writerow(prefix + row)
            
    conn_clinica.close()
    return output.getvalue()


@app.get("/api/esporta/csv")
def esporta_csv():
    """Genera ed esporta un file CSV contenente i dati clinici dei pazienti o lo storico visite."""
    tipo = request.args.get("tipo", "visite")  # "pazienti" o "visite"
    anonimizza = request.args.get("anonimizza", "false").lower() == "true"
    
    try:
        output_val = genera_dati_csv(tipo, anonimizza)
        try:
            import auth
            auth.registra_audit("export_csv", f"tipo={tipo} anonima={anonimizza}")
        except Exception:
            pass
        # BOM UTF-8 per Excel italiano
        bom_utf8 = b'\xef\xbb\xbf'
        response_data = bom_utf8 + output_val.encode('utf-8')
        
        from flask import make_response
        response = make_response(response_data)
        response.headers["Content-Disposition"] = f"attachment; filename=esportazione_{tipo}_{'anonima' if anonimizza else 'completa'}.csv"
        response.headers["Content-Type"] = "text/csv; charset=utf-8"
        return response
    except Exception as e:
        log.exception("Errore nella rotta esporta_csv di Flask")
        return jsonify({"errore": str(e)}), 500
